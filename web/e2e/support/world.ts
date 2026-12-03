/**
 * The live world of the Playwright journeys (plan WEB A7): members made through the PUBLIC API exactly as the live
 * checks in scripts/verify do (members-join-check.sh, catalogue-check.sh, orders-check.sh) — invite → link from the
 * local capture inbox → join → sign in by phone OTP → evidence → the operator approves. Fresh fictional phones per run.
 *
 * The harness (not the web app) uses the operator key from OPERATOR_KEY for operator steps; the web app itself never
 * sends an API key. Every session and key made here is signed out / revoked by `teardown()` (NB-032).
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { execFile } from 'node:child_process';
import { expect, type Page } from '@playwright/test';
import { BACKEND, latestCode, latestToken, markMessages } from './captured';
import { remember } from './secrets';

export const API_BASE = 'http://127.0.0.1:8300';
const ACTOR = 'ops:web-e2e';
export const PINCODE = '560034' as const;
/** Koramangala, Bengaluru: the committed pincode seed's centroid area (catalogue-check.sh). */
const LAB_LOCATION = { latitude: 12.9352, longitude: 77.6245 };
export const LAB_PRICES: Readonly<Record<string, number>> = { CBC: 30000, HBA1C: 50000, LIPID: 60000 };

/** Harness code reads API bodies loosely and checks them with expect(). */
export type Json = { [key: string]: any };

export interface Answer { status: number; body: Json; headers: Headers }

export interface TestClinic {
  id: string; name: string; adminPhone: string; adminDoctorId: string;
  /** A second doctor of the clinic with their own DOCTOR login. */
  doctorId: string; doctorName: string; doctorPhone: string; staffPhone: string;
}
export interface TestLab { id: string; name: string; adminPhone: string; staffPhone: string; pincode: typeof PINCODE;
  codes: string[] }

/** Letters only: names never carry digit runs (the API refuses identifier-shaped text in names). */
function letters(n: number): string {
  return Array.from({ length: n }, () => String.fromCharCode(65 + Math.floor(Math.random() * 26))).join('');
}
const RUN = letters(6);
export function runId(): string { return RUN; }

/** A fictional Indian mobile number, new every call (OTP limits are per number). Recorded as a run secret. */
export function freshPhone(): string {
  const digits = `99${String(Math.floor(Math.random() * 1e8)).padStart(8, '0')}`;
  remember(digits);
  return `+91${digits}`;
}

/** A fictional person's name unique to this run (scanned for in the logs). */
export function freshName(prefix: string): string {
  const name = `${prefix} ${RUN}${letters(3)}`;
  remember(name);
  return name;
}

// ----------------------------------------------------------------------------------------------------------- calls
type Auth = 'none' | 'op' | { session: string } | { key: string };

const sessions = new Set<string>();
const keys = new Map<string, string>();   // key id → raw key (revoked at teardown)
const memberSessions = new Map<string, string>();   // member id → its admin's session
const appKeys = new Map<string, string>();   // app member id → its key (revoked at teardown through `keys`)

export async function call(method: string, path: string, auth: Auth, body?: unknown,
  extra: Record<string, string> = {}): Promise<Answer> {
  const headers = new Headers({ Accept: 'application/json', ...extra });
  if (auth === 'op') {
    const key = process.env.OPERATOR_KEY;
    if (!key) throw new Error('OPERATOR_KEY is not set (run through scripts/verify/web-e2e.sh)');
    headers.set('X-API-Key', key);
    headers.set('X-Actor-Id', ACTOR);
  } else if (auth !== 'none' && 'session' in auth) {
    headers.set('Authorization', `Bearer ${auth.session}`);
  } else if (auth !== 'none' && 'key' in auth) {
    headers.set('X-API-Key', auth.key);
  }
  if (body !== undefined) headers.set('Content-Type', 'application/json');
  const res = await fetch(`${API_BASE}${path}`, { method, headers,
    body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await res.text();
  let parsed: Json = {};
  try { parsed = text ? JSON.parse(text) as Json : {}; } catch { parsed = { raw: text }; }
  return { status: res.status, body: parsed, headers: res.headers };
}

/** `call`, failing the test (with the API's refusal code, never the body) unless the status is `want`. */
export async function must(want: number, method: string, path: string, auth: Auth, body?: unknown,
  extra?: Record<string, string>): Promise<Json> {
  const answer = await call(method, path, auth, body, extra);
  if (answer.status !== want) {
    const code = (answer.body.detail as Json | undefined)?.code ?? '';
    throw new Error(`${method} ${path.replace(/(oni|onp|ons|onk)_[A-Za-z0-9_-]+/g, '$1_…')} → ${answer.status} ${code}`
      + ` (expected ${want})`);
  }
  return answer.body;
}

export interface ApiCaller {
  call(method: string, path: string, body?: unknown, extra?: Record<string, string>): Promise<Answer>;
  must(want: number, method: string, path: string, body?: unknown, extra?: Record<string, string>): Promise<Json>;
}

function callerFor(auth: Auth): ApiCaller {
  return {
    call: (method, path, body, extra) => call(method, path, auth, body, extra),
    must: (want, method, path, body, extra) => must(want, method, path, auth, body, extra),
  };
}

/** The operator, through the harness's operator key. */
export const operator: ApiCaller = callerFor('op');

/** A member's first admin (its session from when the world made it). */
export function apiAs(member: { id: string }): ApiCaller {
  const token = memberSessions.get(member.id);
  if (!token) throw new Error('this member was not made by the world');
  return callerFor({ session: token });
}

/** A person's own API session (phone OTP read from the capture inbox). */
export async function signInApi(phone: string): Promise<{ token: string; signed: Json }> {
  const before = await markMessages(phone);
  const requested = await must(202, 'POST', '/api/v1/auth/otp/request', 'none', { phone });
  const code = await latestCode(phone, 'OTP', before);
  const signed = await must(200, 'POST', '/api/v1/auth/otp/verify', 'none',
    { challenge_id: requested.challenge_id, code });
  const token = String(signed.session_token);
  remember(token);
  sessions.add(token);
  return { token, signed };
}

export function sessionCaller(token: string): ApiCaller { return callerFor({ session: token }); }

async function versionOf(memberId: string): Promise<number> {
  return Number((await must(200, 'GET', `/api/v1/admin/members/${memberId}`, 'op')).profile_version);
}

/** The member's admin adds evidence; the operator approves the member with it, naming the version it saw. */
export async function approve(memberId: string, adminToken: string, kind: string): Promise<void> {
  const evidence = await must(201, 'POST', '/api/v1/members/me/evidence', { session: adminToken },
    { kind, document_name: 'doc.pdf', content_type: 'application/pdf', size_bytes: 1000 });
  await must(200, 'POST', `/api/v1/admin/members/${memberId}/verification`, 'op', { decision: 'APPROVE',
    note: 'Checked', evidence_ids: [evidence.id], profile_version: await versionOf(memberId) });
}

/** The operator verifies one doctor of a clinic (its own council-register lookup). */
export async function approveDoctor(clinicId: string, doctorId: string): Promise<void> {
  const lookup = await must(201, 'POST', `/api/v1/admin/members/${clinicId}/evidence`, 'op', { kind: 'HPR_LOOKUP',
    doctor_id: doctorId, document_name: 'council-lookup.pdf', content_type: 'application/pdf', size_bytes: 100 });
  await must(200, 'POST', `/api/v1/admin/members/${clinicId}/doctors/${doctorId}/verification`, 'op', {
    decision: 'APPROVE', note: 'Council register checked', evidence_ids: [lookup.id],
    profile_version: await versionOf(clinicId) });
}

/** An admin invites a person; the person accepts through the texted link (the link proves the phone). */
export async function inviteStaff(adminToken: string, role: string, phone: string, extra: Json = {}): Promise<void> {
  const before = await markMessages(phone);
  await must(201, 'POST', '/api/v1/members/me/staff-invites', { session: adminToken },
    { role, full_name: freshName('Staff'), phone, ...extra });
  const token = await latestToken(phone, 'STAFF_INVITE', before);
  await must(200, 'POST', '/api/v1/public/invites/complete', 'none', { token, data: { accept: true } });
}

function clinicAddress(): Json {
  return { line1: '9 Test Lane', city: 'Bengaluru', state: 'KA', pincode: PINCODE };
}

function registration(): string {
  return `KA/WEB/${RUN}${Math.floor(Math.random() * 1e4)}`;
}

// ---------------------------------------------------------------------------------------------------------- makers
/** An approved clinic: its admin is doctor 1; doctor 2 has a DOCTOR login; one CLINIC_STAFF person. */
export async function makeClinic(): Promise<TestClinic> {
  const adminPhone = freshPhone();
  const name = `Web E2E Clinic ${RUN}${letters(3)} - TEST ONLY`;
  const adminName = freshName('Dr. Admin');
  const before = await markMessages(adminPhone);
  await must(202, 'POST', '/api/v1/public/sign-up', 'none',
    { kind: 'CLINIC', legal_name: name, channel: 'SMS', destination: adminPhone });
  const link = await latestToken(adminPhone, 'MEMBER_INVITE', before);
  const joined = await must(200, 'POST', '/api/v1/public/invites/complete', 'none', { token: link, data: { kind: 'CLINIC',
    legal_name: name, address: clinicAddress(),
    doctors: [{ full_name: adminName, council: 'SMC-KA', registration_number: registration() }],
    admin: { full_name: adminName, phone: adminPhone, doctor_index: 0 } } });
  const id = String(joined.member_id);
  const { token } = await signInApi(adminPhone);
  memberSessions.set(id, token);
  await approve(id, token, 'OTHER');
  const doctors = await must(200, 'GET', '/api/v1/members/me/doctors', { session: token });
  const adminDoctorId = String(doctors.items[0].id);
  await approveDoctor(id, adminDoctorId);

  const doctorName = freshName('Dr. Second');
  const doctor = await must(201, 'POST', '/api/v1/members/me/doctors', { session: token },
    { full_name: doctorName, council: 'SMC-KA', registration_number: registration() });
  const doctorId = String(doctor.id);
  await approveDoctor(id, doctorId);
  const doctorPhone = freshPhone();
  await inviteStaff(token, 'DOCTOR', doctorPhone, { full_name: doctorName, doctor_id: doctorId });
  const staffPhone = freshPhone();
  await inviteStaff(token, 'CLINIC_STAFF', staffPhone);
  return { id, name, adminPhone, adminDoctorId, doctorId, doctorName, doctorPhone, staffPhone };
}

let labCount = 0;

/** An approved lab near 560034, accepting orders, with CBC/HBA1C/LIPID priced (unless `priced: false`), and staff. */
export async function makeLab(opts: { priced?: boolean; name?: string; hfrId?: string } = {}): Promise<TestLab> {
  labCount += 1;
  const adminPhone = freshPhone();
  const name = opts.name ?? `Web E2E Lab ${RUN}${letters(3)} - TEST ONLY`;
  const before = await markMessages(adminPhone);
  const invite = await must(201, 'POST', '/api/v1/admin/invites', 'op',
    { kind: 'LAB', legal_name: name, channel: 'SMS', destination: adminPhone });
  const id = String(invite.member_id);
  const link = await latestToken(adminPhone, 'MEMBER_INVITE', before);
  await must(200, 'POST', '/api/v1/public/invites/complete', 'none', { token: link, data: { kind: 'LAB', legal_name: name,
    address: { line1: '5 Web Check Road', city: 'Bengaluru', district: 'Bengaluru Urban', state: 'KA',
      pincode: PINCODE },
    ce_registration: { number: `KA/CE/WEB/${RUN}${labCount}`, state: 'KA' }, location: LAB_LOCATION,
    opening_hours: [{ day: 'MON', opens: '07:00', closes: '20:00' }],
    admin: { full_name: freshName('Lab Admin'), phone: adminPhone } } });
  const { token } = await signInApi(adminPhone);
  memberSessions.set(id, token);
  // Its ABDM facility id, set while PENDING so it applies at once (results-check.sh, plan 02 rule).
  if (opts.hfrId) await must(200, 'PATCH', '/api/v1/members/me', { session: token }, { hfr_id: opts.hfrId });
  await approve(id, token, 'CE_REGISTRATION');
  await must(200, 'PUT', '/api/v1/members/me/accepting-orders', { session: token }, { accepting: true });
  const codes = Object.keys(LAB_PRICES);
  if (opts.priced !== false) {
    for (const code of codes) {
      await must(200, 'PUT', `/api/v1/members/me/tests/${code}`, { session: token }, { price_paise: LAB_PRICES[code] });
    }
  }
  const staffPhone = freshPhone();
  await inviteStaff(token, 'LAB_STAFF', staffPhone);
  return { id, name, adminPhone, staffPhone, pincode: PINCODE, codes };
}

async function makeApp(appKind: 'EHR' | 'PHR'): Promise<{ id: string; name: string; key: string; keyId: string }> {
  const phone = freshPhone();
  const name = `Web E2E ${appKind} ${RUN} - TEST ONLY`;
  let before = await markMessages(phone);
  const invite = await must(201, 'POST', '/api/v1/admin/invites', 'op',
    { kind: 'APP', legal_name: name, channel: 'SMS', destination: phone });
  const id = String(invite.member_id);
  const link = await latestToken(phone, 'MEMBER_INVITE', before);
  await must(200, 'POST', '/api/v1/public/invites/complete', 'none',
    { token: link, data: { kind: 'APP', legal_name: name, app_kind: appKind, webhook_url: 'https://app.example/hooks' } });
  const evidence = await must(201, 'POST', `/api/v1/admin/members/${id}/evidence`, 'op', { kind: 'COMPANY_REGISTRATION',
    document_name: 'mca.pdf', content_type: 'application/pdf', size_bytes: 100 });
  await must(200, 'POST', `/api/v1/admin/members/${id}/verification`, 'op', { decision: 'APPROVE', note: 'Checked',
    evidence_ids: [evidence.id], profile_version: await versionOf(id) });
  before = await markMessages(phone);
  await must(201, 'POST', `/api/v1/admin/members/${id}/api-keys`, 'op', { name: 'web e2e' },
    { 'Idempotency-Key': `web-e2e-${RUN}-${id}` });
  const claim = await latestToken(phone, 'KEY_CLAIM', before);
  const issued = await must(201, 'POST', '/api/v1/public/api-key-claims/collect', 'none', { token: claim, claim: true });
  const key = String(issued.key);
  remember(key);
  keys.set(String(issued.id), key);
  appKeys.set(id, key);
  return { id, name, key, keyId: String(issued.id) };
}

/** An approved EHR app with a key, authorised by the clinic (unless `authorise: false`). */
export async function makeEhrApp(clinic: TestClinic, opts: { authorise?: boolean } = {}): Promise<{ id: string; name: string }> {
  const app = await makeApp('EHR');
  if (opts.authorise !== false) {
    await apiAs(clinic).must(201, 'POST', '/api/v1/members/me/app-authorisations', { app_member_id: app.id },
      { 'Idempotency-Key': `web-e2e-auth-${app.id}` });
  }
  return { id: app.id, name: app.name };
}

/** An approved family (PHR) app with a key. */
export async function makePhrApp(): Promise<{ id: string; name: string }> {
  const app = await makeApp('PHR');
  return { id: app.id, name: app.name };
}

/** An app made by the world, calling with its key and `X-Actor-Id` (a family app names the person acting). */
export function appAs(app: { id: string }, actor = 'fam:web-e2e-holder'): ApiCaller {
  const key = appKeys.get(app.id);
  if (!key) throw new Error('this app was not made by the world');
  return {
    call: (method, path, body, extra) => call(method, path, { key }, body, { 'X-Actor-Id': actor, ...extra }),
    must: (want, method, path, body, extra) => must(want, method, path, { key }, body, { 'X-Actor-Id': actor, ...extra }),
  };
}

/** A family order body as family-check.sh's `family_body` (consent recorded an hour ago). */
export function familyOrderBody(o: { phone: string; name: string; ref: string; account: string; relationship: string;
  basis: string; age: number; mode: string; labId?: string; tests?: string[] }): Json {
  return {
    patient: { ref: o.ref, full_name: o.name, phone: o.phone, age_years: o.age, sex: 'FEMALE' },
    tests: o.tests ?? ['CBC', 'HBA1C'],
    lab_choice: { mode: o.mode, ...(o.labId ? { lab_id: o.labId } : {}) },
    family: { account_ref: o.account, relationship: o.relationship,
      consent: { basis: o.basis, recorded_at: new Date(Date.now() - 3_600_000).toISOString(), text_version: 'web-e2e-consent-v1' } },
  };
}

/** A fresh ABDM facility id (one approved lab per HFR id): IN29 + 8 digits. */
export function freshHfrId(): string {
  return `IN29${String(Math.floor(Math.random() * 1e8)).padStart(8, '0')}`;
}

/** A test report PDF (as results-check.sh makes them): a PDF header, random bytes, a trailer. */
export function testPdf(): Buffer {
  const random = Buffer.alloc(60_000);
  for (let i = 0; i < random.length; i += 1) random[i] = Math.floor(Math.random() * 256);
  return Buffer.concat([Buffer.from('%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<< /Type /Catalog >>\nendobj\nstream\n', 'latin1'),
    random, Buffer.from('\nendstream\ntrailer\n%%EOF\n', 'latin1')]);
}

/** The lab's raw upload (`POST /lab/orders/{id}/report-files`, application/pdf) as its first admin → the file id. */
export async function uploadReportFile(lab: { id: string }, orderId: string, pdf: Buffer): Promise<string> {
  const token = memberSessions.get(lab.id);
  if (!token) throw new Error('this lab was not made by the world');
  const res = await fetch(`${API_BASE}/api/v1/lab/orders/${orderId}/report-files`, { method: 'POST',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/pdf' }, body: new Uint8Array(pdf) });
  const body = await res.json() as Json;
  if (res.status !== 201) throw new Error(`report upload → ${res.status} ${String(body.detail?.code ?? '')}`);
  return String(body.file_id);
}

// ------------------------------------------------------------------------------------------------------- browser
/** Signs in on the real sign-in page by phone and code; the session is signed out again at teardown. */
export async function signIn(page: Page, phone: string): Promise<void> {
  await page.goto('/sign-in');
  const before = await markMessages(phone);
  await page.getByLabel(/Mobile number/).fill(phone.slice(3));
  await page.getByRole('button', { name: 'Send code' }).click();
  await expect(page.getByLabel(/6-digit code/)).toBeVisible();
  const code = await latestCode(phone, 'OTP', before);
  await page.getByLabel(/6-digit code/).fill(code);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await page.waitForURL((url) => !url.pathname.startsWith('/sign-in'));
  const token = await page.evaluate(() => {
    const raw = sessionStorage.getItem('ons.session');
    return raw ? String((JSON.parse(raw) as { token?: unknown }).token ?? '') : '';
  });
  if (token) { remember(token); sessions.add(token); }
}

/** The patient session token this page holds (onp.session) is a run secret too: the logs are scanned for it (SEC-6). */
export async function rememberPatientSession(page: Page): Promise<void> {
  const token = await page.evaluate(() => {
    const raw = sessionStorage.getItem('onp.session');
    return raw ? String((JSON.parse(raw) as { token?: unknown }).token ?? '') : '';
  });
  if (token) remember(token);
}

/** The patient session token this page holds, for the harness's own reads of what the API says to that patient. */
export async function patientTokenOf(page: Page): Promise<string> {
  const token = await page.evaluate(() => {
    const raw = sessionStorage.getItem('onp.session');
    return raw ? String((JSON.parse(raw) as { token?: unknown }).token ?? '') : '';
  });
  if (!token) throw new Error('this page holds no patient session');
  remember(token);
  return token;
}

/**
 * A texted patient link opened on the page: the code asked for and typed (plan WEB A20's door). Waits for the first
 * page behind the door: the order ("Order reference:") or, for a RESULT link, the results.
 */
export async function openPatientLink(page: Page, link: string, phone: string): Promise<void> {
  await page.goto(link);
  await expect(page).toHaveURL(/\/o$/);
  const before = await markMessages(phone);
  await page.getByRole('button', { name: 'Send me the code' }).click();
  await expect(page.getByLabel(/6-digit code/)).toBeVisible();
  await page.getByLabel(/6-digit code/).fill(await latestCode(phone, 'OTP', before));
  await page.getByRole('button', { name: 'Open my order' }).click();
  await expect(page.getByText('Order reference:').or(page.getByRole('heading', { name: 'Your results' })).first())
    .toBeVisible();
  await rememberPatientSession(page);
}

/** Polls `probe` until it returns a value (not null/undefined/false), up to `seconds` — a deadline (DONT-DO #129). */
export async function waitUntil<T>(what: string, seconds: number, probe: () => Promise<T | null | undefined | false>,
  everyMs = 1000): Promise<T> {
  const deadline = Date.now() + seconds * 1000;
  for (;;) {
    const got = await probe();
    if (got !== null && got !== undefined && got !== false) return got;
    if (Date.now() >= deadline) throw new Error(`timed out after ${seconds} s: ${what}`);
    await new Promise((r) => { setTimeout(r, everyMs); });
  }
}

/** A Luhn-valid fictional 14-digit ABHA number `91-XXXX-XXXX-XXXX` (as abdm-check.sh makes them); both of its digit
 *  forms are recorded as run secrets. */
export function freshAbhaNumber(): string {
  let d = '91';
  for (let i = 0; i < 11; i += 1) d += String(Math.floor(Math.random() * 10));
  let total = 0;
  [...d].reverse().forEach((c, i) => {
    const n = Number(c);
    total += i % 2 === 0 ? (n * 2 > 9 ? n * 2 - 9 : n * 2) : n;
  });
  d += String((10 - (total % 10)) % 10);
  remember(d);
  remember(d.slice(2));
  return `${d.slice(0, 2)}-${d.slice(2, 6)}-${d.slice(6, 10)}-${d.slice(10)}`;
}

// ------------------------------------------------------------------------------------------------- operator person
/**
 * The run's ONE operator person (plan WEB C4; web-e2e.sh creates it, signs it in once through the API and deactivates
 * it at the end — B6). Its session reaches the page through `sessionStorage` before any script of the app runs, as if
 * it had signed in in this tab; it is NOT in `sessions` (this worker's teardown never signs it out — later spec files
 * still need it; web-e2e.sh ends it). A journey must not press "Sign out" or idle it out.
 */
export async function asOperatorPerson(page: Page): Promise<void> {
  const file = process.env.E2E_OPERATOR_SESSION_FILE;
  if (!file) throw new Error('E2E_OPERATOR_SESSION_FILE is not set (run through scripts/verify/web-e2e.sh)');
  const s = JSON.parse(readFileSync(file, 'utf8')) as { token: string; expiresAt: string; membershipId: string };
  remember(s.token);
  await page.addInitScript((stored) => {
    if (window.location.origin !== 'http://127.0.0.1:5173') return;
    const now = Date.now();
    const kept = sessionStorage.getItem('ons.session');
    if (kept && (JSON.parse(kept) as { token?: string }).token === stored.token) return;
    sessionStorage.setItem('ons.session', JSON.stringify({ ...stored, lastActivityAt: now }));
  }, s);
}

// ------------------------------------------------------------------------------------------------------- database
function ownerUrl(): URL {
  const text = readFileSync(resolve(BACKEND, 'alembic/.env'), 'utf8');
  const line = text.split('\n').find((l) => l.startsWith('MIGRATION_DATABASE_URL='));
  if (!line) throw new Error('MIGRATION_DATABASE_URL missing from backend/alembic/.env');
  return new URL(line.slice('MIGRATION_DATABASE_URL='.length).trim().replace('+asyncpg', ''));
}

/** One SQL statement as the database owner (read-back checks). Credentials go in PG* variables, never argv. */
export function ownerSql(sql: string): Promise<string> {
  const url = ownerUrl();
  const env: NodeJS.ProcessEnv = { PATH: process.env.PATH, PGUSER: decodeURIComponent(url.username),
    PGPASSWORD: decodeURIComponent(url.password), PGHOST: url.hostname, PGPORT: url.port || '5432',
    PGDATABASE: url.pathname.replace(/^\//, '') };
  return new Promise((ok, fail) => {
    execFile('psql', ['-tA', '-v', 'ON_ERROR_STOP=1', '-c', sql], { env, timeout: 30_000 }, (err, stdout) => {
      if (err) fail(new Error('owner SQL failed')); else ok(stdout.trim());
    });
  });
}

// ------------------------------------------------------------------------------------------------------- teardown
/**
 * Every session this worker made is signed out (then refused: 401) and every key revoked (200, then 401 — NB-032).
 * The run's operator PERSON is not signed out here: web-e2e.sh deactivates it at the end of the run (plan WEB C4, B6).
 */
export async function teardown(): Promise<void> {
  for (const token of sessions) {
    const out = await call('POST', '/api/v1/auth/sign-out', { session: token });
    expect([200, 401]).toContain(out.status);
    expect((await call('GET', '/api/v1/auth/me', { session: token })).status).toBe(401);
  }
  sessions.clear();
  memberSessions.clear();
  for (const [id, key] of keys) {
    await must(200, 'POST', `/api/v1/admin/api-keys/${id}/revoke`, 'op');
    expect((await call('GET', '/api/v1/members/me', { key })).status).toBe(401);
  }
  keys.clear();
  appKeys.clear();
}
