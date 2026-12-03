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

let source: CredentialSource = { session: () => null, patient: () => null };
const sessionListeners = new Set<() => void>();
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
export function onSessionInvalid(cb: () => void): () => void {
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

function sessionFailed(token: string): void {
  if (reportedSession === token) return;
  reportedSession = token;
  notify(sessionListeners);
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

  if (!res.ok) {
    const err = await readError(res);
    if (sessionToken && ((res.status === 401 && err.code === 'INVALID_SESSION')
      || (res.status === 403 && err.code === 'MEMBERSHIP_NOT_YOURS'))) sessionFailed(sessionToken);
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
