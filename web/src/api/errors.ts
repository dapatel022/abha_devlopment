/**
 * The API's one error shape is {"detail": {"code", "message", "field"}} (backend/app/errors.py:_body).
 * The client turns every failure — an API refusal, a network failure, a time-out, an unreadable answer — into an
 * ApiError, so pages handle exactly one kind of failure. Nothing here logs anything.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly field: string | null;

  constructor(status: number, code: string, message: string, field: string | null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.field = field;
  }
}

export type ErrorKind = 'auth' | 'forbidden' | 'not_found' | 'gone' | 'conflict' | 'validation' | 'too_large' | 'rate'
  | 'server' | 'network';

/** Client-made codes (status 0 = no answer reached us). */
export const CLIENT_CODES = {
  network: 'NETWORK_ERROR',
  timeout: 'TIMEOUT',
  aborted: 'ABORTED',
  badResponse: 'BAD_RESPONSE',
  noSession: 'INVALID_SESSION',
  noPatientSession: 'PATIENT_SESSION_INVALID',
  /** A request path the client refused to send (a value with `..`, `/`, `?`, `#` or `%` — web review r1, SEC-1). */
  badPath: 'BAD_PATH',
} as const;

export function kindOf(e: ApiError): ErrorKind {
  if (e.code === CLIENT_CODES.badResponse) return 'server';
  switch (e.status) {
    case 0: return 'network';
    case 400: return 'validation';
    case 401: return 'auth';
    case 403: return 'forbidden';
    case 404: return 'not_found';
    case 409: return 'conflict';
    case 410: return 'gone';
    case 413: return 'too_large';
    case 422: return 'validation';
    case 429: return 'rate';
    default: return 'server';
  }
}

/** What a screen should offer: re-read (stale screen), retry (transient), sign in, wait (rate limit), or nothing. */
export type Recovery = 'reload' | 'retry' | 'sign_in' | 'wait' | 'none';

export function recoveryFor(e: ApiError): Recovery {
  switch (kindOf(e)) {
    case 'conflict': return 'reload';
    case 'network':
    case 'server': return 'retry';
    case 'auth': return 'sign_in';
    case 'rate': return 'wait';
    default: return 'none';
  }
}
