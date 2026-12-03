/**
 * The one way the web app talks to the API (plan WEB A2). Same origin only (`/api/v1/…`; Vite or the hosting proxy
 * forwards it), no cookies, no API key, no X-Actor-Id — the web app is a client like any other (Global Constraints).
 * Credentials come from a source the session code registers; this module never stores anything itself.
 */
import { ApiError, CLIENT_CODES } from './errors';
import { TEXT } from '../text/en';

export type AuthKind = 'session' | 'patient' | 'none';
export type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
export type ApiPath = `/api/v1/${string}`;

export interface ApiOptions {
  auth?: AuthKind;
  body?: unknown;
  raw?: Blob;
  contentType?: string;
  idempotencyKey?: string;
  signal?: AbortSignal;
  timeoutMs?: number;
  /** Told the status of a SUCCESSFUL answer, for the few routes whose 200 and 201 mean different things
   *  (e.g. a payment recorded now vs. already recorded). */
  onStatus?: (status: number) => void;
}

export interface CredentialSource {
  session(): { token: string; membershipId: string | null } | null;
  patient(): string | null;
}

export const DEFAULT_TIMEOUT_MS = 25_000;

// ------------------------------------------------------------------------------------------------- server time
// Expiry decisions (a PDF link, the patient's visit) compare the SERVER's `expires_at` with "now": a phone whose clock
// is wrong by half an hour would end every visit at once (web review r1, Y-5). Each answer's `Date` header gives the
// server's clock; the median of the last few offsets is used (one odd header changes nothing).
const OFFSETS: number[] = [];
const KEEP_OFFSETS = 5;

function noteServerDate(header: string | null, localMs: number): void {
  if (!header) return;
  const server = Date.parse(header);
  if (Number.isNaN(server)) return;
  OFFSETS.push(server - localMs);
  if (OFFSETS.length > KEEP_OFFSETS) OFFSETS.shift();
}

/** The server's clock as best known (the device clock until an answer arrived). */
export function serverNow(): number {
  if (OFFSETS.length === 0) return Date.now();
  const sorted = [...OFFSETS].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  const offset = sorted.length % 2 ? sorted[mid]! : Math.round((sorted[mid - 1]! + sorted[mid]!) / 2);
  return Date.now() + offset;
}

/** The current offset of the server's clock from this device's (ms; 0 until an answer arrived). */
export function serverOffsetMs(): number {
  return serverNow() - Date.now();
}

export function resetServerClock(): void {
  OFFSETS.length = 0;
}

// ------------------------------------------------------------------------------------------------- path guard
const ORIGIN = 'https://app.invalid';

/** Defence in depth behind apiPath (web review r1, SEC-1): a path the browser would rewrite is never sent. */
function pathIsSafe(path: string): boolean {
  if (/[#\\\u0000-\u001f\u007f]/.test(path)) return false;
  const pathPart = path.split('?')[0] ?? '';
  if (/%/.test(pathPart) || pathPart.includes('//')) return false;
  if (pathPart.split('/').some((seg) => seg === '.' || seg === '..')) return false;
  try {
    return new URL(pathPart, ORIGIN).pathname === pathPart;
  } catch {
    return false;
  }
}

let source: CredentialSource = { session: () => null, patient: () => null };
export type SessionFailure = 'INVALID_SESSION' | 'MEMBERSHIP_NOT_YOURS';
const sessionListeners = new Set<(why: SessionFailure) => void>();
const patientListeners = new Set<() => void>();
const notAcceptedListeners = new Set<() => void>();
// The credential each listener group was last told about: one failed credential → one notification, however many
// requests were in flight with it (a page polling three routes signs out once).
let reportedSession: string | null = null;
let reportedPatient: string | null = null;

export function setCredentialSource(src: CredentialSource): void {
  source = src;
  reportedSession = null;
  reportedPatient = null;
}

/** 401 INVALID_SESSION and 403 MEMBERSHIP_NOT_YOURS: the session (or the membership it acts for) is gone. */
export function onSessionInvalid(cb: (why: SessionFailure) => void): () => void {
  sessionListeners.add(cb);
  return () => { sessionListeners.delete(cb); };
}

/** 403 MEMBERSHIP_NOT_ACCEPTED: the chosen membership waits for the person's own acceptance (account page). */
export function onMembershipNotAccepted(cb: () => void): () => void {
  notAcceptedListeners.add(cb);
  return () => { notAcceptedListeners.delete(cb); };
}

/** 401 PATIENT_SESSION_INVALID. */
export function onPatientSessionInvalid(cb: () => void): () => void {
  patientListeners.add(cb);
  return () => { patientListeners.delete(cb); };
}

/** One key per user intent (one "Place order" press), reused on every retry of that intent. */
export function newIdempotencyKey(): string {
  return crypto.randomUUID();
}

function notify(listeners: Set<() => void>): void {
  for (const cb of [...listeners]) cb();
}

function sessionFailed(token: string, why: SessionFailure): void {
  if (reportedSession === token) return;
  reportedSession = token;
  for (const cb of [...sessionListeners]) cb(why);
}

function patientFailed(token: string): void {
  if (reportedPatient === token) return;
  reportedPatient = token;
  notify(patientListeners);
}

async function readError(res: Response): Promise<ApiError> {
  let parsed: unknown;
  try {
    parsed = await res.json();
  } catch {
    return new ApiError(res.status, CLIENT_CODES.badResponse, TEXT.errors.badResponse, null);
  }
  const detail = (parsed as { detail?: unknown } | null)?.detail;
  if (detail && typeof detail === 'object' && typeof (detail as { code?: unknown }).code === 'string') {
    const d = detail as { code: string; message?: unknown; field?: unknown };
    return new ApiError(res.status, d.code, typeof d.message === 'string' ? d.message : TEXT.errors.server,
      typeof d.field === 'string' ? d.field : null);
  }
  if (typeof detail === 'string') return new ApiError(res.status, 'HTTP_ERROR', detail, null);
  return new ApiError(res.status, CLIENT_CODES.badResponse, TEXT.errors.badResponse, null);
}

export async function api<T>(method: Method, path: ApiPath, opts: ApiOptions = {}): Promise<T> {
  if (!pathIsSafe(path)) throw new ApiError(400, CLIENT_CODES.badPath, TEXT.errors.badPath, null);
  const auth = opts.auth ?? 'session';
  const headers = new Headers({ Accept: 'application/json' });
  let sessionToken: string | null = null;
  let patientToken: string | null = null;

  if (auth === 'session') {
    const s = source.session();
    if (!s) throw new ApiError(401, CLIENT_CODES.noSession, TEXT.errors.signedOut, null);
    sessionToken = s.token;
    headers.set('Authorization', `Bearer ${s.token}`);
    if (s.membershipId) headers.set('X-Membership-Id', s.membershipId);
  } else if (auth === 'patient') {
    patientToken = source.patient();
    if (!patientToken) throw new ApiError(401, CLIENT_CODES.noPatientSession, TEXT.errors.patientSignedOut, null);
    headers.set('X-Patient-Token', patientToken);
  }

  let body: BodyInit | undefined;
  if (opts.raw !== undefined) {
    body = opts.raw;
    headers.set('Content-Type', opts.contentType ?? (opts.raw.type || 'application/octet-stream'));
  } else if (opts.body !== undefined) {
    body = JSON.stringify(opts.body);
    headers.set('Content-Type', 'application/json');
  }
  if (opts.idempotencyKey) headers.set('Idempotency-Key', opts.idempotencyKey);

  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; controller.abort(); }, opts.timeoutMs ?? DEFAULT_TIMEOUT_MS);
  const onCallerAbort = () => controller.abort();
  if (opts.signal?.aborted) controller.abort();
  opts.signal?.addEventListener('abort', onCallerAbort);

  let res: Response;
  try {
    res = await fetch(path, {
      method, headers, body, signal: controller.signal,
      credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer', redirect: 'error', mode: 'same-origin',
    });
  } catch {
    if (timedOut) throw new ApiError(0, CLIENT_CODES.timeout, TEXT.errors.timeout, null);
    if (opts.signal?.aborted) throw new ApiError(0, CLIENT_CODES.aborted, TEXT.errors.network, null);
    throw new ApiError(0, CLIENT_CODES.network, TEXT.errors.network, null);
  } finally {
    clearTimeout(timer);
    opts.signal?.removeEventListener('abort', onCallerAbort);
  }
  noteServerDate(res.headers.get('Date'), Date.now());

  if (!res.ok) {
    const err = await readError(res);
    if (sessionToken && res.status === 401 && err.code === 'INVALID_SESSION') sessionFailed(sessionToken, 'INVALID_SESSION');
    if (sessionToken && res.status === 403 && err.code === 'MEMBERSHIP_NOT_YOURS') {
      sessionFailed(sessionToken, 'MEMBERSHIP_NOT_YOURS');
    }
    if (sessionToken && res.status === 403 && err.code === 'MEMBERSHIP_NOT_ACCEPTED') notify(notAcceptedListeners);
    if (patientToken && res.status === 401 && err.code === 'PATIENT_SESSION_INVALID') patientFailed(patientToken);
    throw err;
  }
  opts.onStatus?.(res.status);
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  if (text === '') return undefined as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new ApiError(res.status, CLIENT_CODES.badResponse, TEXT.errors.badResponse, null);
  }
}
