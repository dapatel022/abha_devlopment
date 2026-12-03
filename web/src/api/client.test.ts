import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { api, newIdempotencyKey, onMembershipNotAccepted, onPatientSessionInvalid, onSessionInvalid, setCredentialSource } from './client';
import { ApiError, kindOf } from './errors';

type Call = { url: string; init: RequestInit };
let calls: Call[] = [];
let answer: (call: Call) => Promise<Response>;

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', ...headers } });
const detail = (status: number, code: string, message = 'msg', field: string | null = null) =>
  json(status, { detail: { code, message, field } });
const headersOf = (c: Call) => new Headers(c.init.headers);

// The answers below are the client's own probes, not a route's answer: each is typed with an inline literal.
beforeEach(() => {
  calls = [];
  answer = async () => json(200, { ok: true } satisfies { ok: boolean });
  vi.stubGlobal('fetch', vi.fn((url: string, init: RequestInit) => {
    const call = { url, init };
    calls.push(call);
    return answer(call);
  }));
  setCredentialSource({
    session: () => ({ token: 'ons_session_token_1', membershipId: '7d3c0e7e-1111-4111-8111-111111111111' }),
    patient: () => 'onp_patient_session_1',
  });
});
afterEach(() => { vi.unstubAllGlobals(); });

async function caught(p: Promise<unknown>): Promise<ApiError> {
  try { await p; } catch (e) { if (e instanceof ApiError) return e; throw e; }
  throw new Error('expected a rejection');
}

describe('api client', () => {
  test('sends_bearer_and_membership_for_session_calls', async () => {
    await api('GET', '/api/v1/orders', { auth: 'session' });
    const h = headersOf(calls[0]!);
    expect(calls[0]!.url).toBe('/api/v1/orders');
    expect(h.get('Authorization')).toBe('Bearer ons_session_token_1');
    expect(h.get('X-Membership-Id')).toBe('7d3c0e7e-1111-4111-8111-111111111111');
    expect(h.get('X-Patient-Token')).toBeNull();
  });

  test('session_is_the_default_auth', async () => {
    await api('GET', '/api/v1/auth/me');
    expect(headersOf(calls[0]!).get('Authorization')).toBe('Bearer ons_session_token_1');
  });

  test('a_session_without_a_chosen_membership_sends_no_membership_header', async () => {
    setCredentialSource({ session: () => ({ token: 'ons_t', membershipId: null }), patient: () => null });
    await api('GET', '/api/v1/auth/me');
    expect(headersOf(calls[0]!).has('X-Membership-Id')).toBe(false);
  });

  test('patient_calls_send_only_the_patient_token', async () => {
    await api('GET', '/api/v1/patient/order', { auth: 'patient' });
    const h = headersOf(calls[0]!);
    expect(h.get('X-Patient-Token')).toBe('onp_patient_session_1');
    expect(h.has('Authorization')).toBe(false);   // kills: a staff session riding along on a patient call
    expect(h.has('X-Membership-Id')).toBe(false);
  });

  test('public_calls_carry_no_credentials', async () => {
    await api('POST', '/api/v1/auth/otp/request', { auth: 'none', body: { phone: '9800000001' } });
    const h = headersOf(calls[0]!);
    for (const name of ['Authorization', 'X-Membership-Id', 'X-Patient-Token']) expect(h.has(name)).toBe(false);
  });

  test('never_sends_x_api_key_or_x_actor_id', async () => {
    for (const auth of ['session', 'patient', 'none'] as const) {
      await api('POST', '/api/v1/orders', { auth, body: { a: 1 }, idempotencyKey: newIdempotencyKey() });
    }
    for (const c of calls) {
      const h = headersOf(c);
      expect(h.has('X-API-Key')).toBe(false);
      expect(h.has('X-Actor-Id')).toBe(false);
    }
  });

  test('fetch_never_includes_cookies', async () => {
    await api('GET', '/api/v1/orders');
    expect(calls[0]!.init.credentials).toBe('omit');
    expect(calls[0]!.init.cache).toBe('no-store');
    expect(calls[0]!.init.referrerPolicy).toBe('no-referrer');
  });

  test('json_body_is_sent_with_its_content_type_and_the_answer_parsed', async () => {
    answer = async () => json(201, { id: 'x' } satisfies { id: string });
    const out = await api<{ id: string }>('POST', '/api/v1/orders', { body: { a: 1 } });
    expect(out).toEqual({ id: 'x' });
    expect(calls[0]!.init.method).toBe('POST');
    expect(calls[0]!.init.body).toBe('{"a":1}');
    expect(headersOf(calls[0]!).get('Content-Type')).toBe('application/json');
  });

  test('empty_answer_is_undefined', async () => {
    answer = async () => new Response(null, { status: 204 });
    expect(await api('DELETE', '/api/v1/members/me/api-keys/x')).toBeUndefined();
  });

  test('parses_the_detail_envelope', async () => {
    answer = async () => detail(422, 'VALIDATION_ERROR', 'Request is not valid', 'patient.phone');
    const err = await caught(api('POST', '/api/v1/orders', { body: {} }));
    expect(err.status).toBe(422);
    expect(err.code).toBe('VALIDATION_ERROR');
    expect(err.message).toBe('Request is not valid');
    expect(err.field).toBe('patient.phone');
    expect(kindOf(err)).toBe('validation');
  });

  test('a_starlette_string_detail_is_kept_as_an_http_error', async () => {
    answer = async () => json(405, { detail: 'Method Not Allowed' });
    const err = await caught(api('GET', '/api/v1/orders'));
    expect(err.code).toBe('HTTP_ERROR');
    expect(err.status).toBe(405);
  });

  test('non_json_error_becomes_server_kind', async () => {
    answer = async () => new Response('<html>Bad gateway</html>', { status: 502, headers: { 'Content-Type': 'text/html' } });
    const err = await caught(api('GET', '/api/v1/orders'));
    expect(kindOf(err)).toBe('server');
    expect(err.code).toBe('BAD_RESPONSE');
    expect(err.message).not.toContain('<html>');   // a proxy's page is never shown as the message
  });

  test('an_unreadable_success_answer_is_a_server_error_not_a_crash', async () => {
    answer = async () => new Response('not json', { status: 200, headers: { 'Content-Type': 'application/json' } });
    const err = await caught(api('GET', '/api/v1/orders'));
    expect(kindOf(err)).toBe('server');
    expect(err.code).toBe('BAD_RESPONSE');
  });

  test('a_failed_fetch_becomes_network_kind', async () => {
    answer = async () => { throw new TypeError('Failed to fetch'); };
    const err = await caught(api('GET', '/api/v1/orders'));
    expect(kindOf(err)).toBe('network');
    expect(err.code).toBe('NETWORK_ERROR');
  });

  test('timeout_after_25_s_becomes_network_kind', async () => {
    vi.useFakeTimers();
    answer = (call) => new Promise((_, reject) => {
      call.init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    });
    let settled = false;
    const p = api('GET', '/api/v1/orders').finally(() => { settled = true; });
    const result = caught(p);
    await vi.advanceTimersByTimeAsync(24_999);
    expect(settled).toBe(false);                    // kills: a shorter default
    await vi.advanceTimersByTimeAsync(1);
    const err = await result;
    expect(err.code).toBe('TIMEOUT');               // kills: no AbortController timeout (the request hangs forever)
    expect(kindOf(err)).toBe('network');
  });

  test('a_callers_abort_is_reported_as_aborted_not_as_a_timeout', async () => {
    answer = (call) => new Promise((_, reject) => {
      call.init.signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    });
    const ctl = new AbortController();
    const p = caught(api('GET', '/api/v1/orders', { signal: ctl.signal }));
    ctl.abort();
    expect((await p).code).toBe('ABORTED');
  });

  test('oversized_upload_413_becomes_too_large_with_the_servers_message', async () => {
    answer = async () => detail(413, 'FILE_TOO_LARGE', 'The report file is larger than 10 MB');
    const err = await caught(api('POST', '/api/v1/lab/orders/x/report-files', { raw: new Blob(['%PDF']), contentType: 'application/pdf' }));
    expect(kindOf(err)).toBe('too_large');
    expect(err.message).toBe('The report file is larger than 10 MB');
  });

  test('raw_upload_sends_the_blob_with_its_content_type', async () => {
    const blob = new Blob(['%PDF-1.7 ...'], { type: 'application/pdf' });
    await api('POST', '/api/v1/lab/orders/x/report-files', { raw: blob, contentType: 'application/pdf' });
    expect(calls[0]!.init.body).toBe(blob);
    expect(headersOf(calls[0]!).get('Content-Type')).toBe('application/pdf');
  });

  test('retry_reuses_the_same_idempotency_key', async () => {
    // One user intent = one key; a retry after a network failure sends the SAME key, so the server makes one order.
    const key = newIdempotencyKey();
    answer = async () => { throw new TypeError('Failed to fetch'); };
    await caught(api('POST', '/api/v1/orders', { body: { a: 1 }, idempotencyKey: key }));
    answer = async () => json(201, { id: 'o1' } satisfies { id: string });
    await api('POST', '/api/v1/orders', { body: { a: 1 }, idempotencyKey: key });
    expect(calls.map((c) => headersOf(c).get('Idempotency-Key'))).toEqual([key, key]);
    expect(newIdempotencyKey()).not.toBe(key);      // a new intent gets a new key
    expect(key).toMatch(/^[0-9a-f-]{36}$/);
  });

  test('no_idempotency_key_unless_given', async () => {
    await api('POST', '/api/v1/orders/x/cancel', { body: {} });
    expect(headersOf(calls[0]!).has('Idempotency-Key')).toBe(false);
  });

  test('invalid_session_fires_the_listener_once', async () => {
    const seen = vi.fn();
    const off = onSessionInvalid(seen);
    answer = async () => detail(401, 'INVALID_SESSION');
    await Promise.all([caught(api('GET', '/api/v1/orders')), caught(api('GET', '/api/v1/orders/alert-counts'))]);
    expect(seen).toHaveBeenCalledTimes(1);   // kills: one sign-out per failed request
    off();
    await caught(api('GET', '/api/v1/orders'));
    expect(seen).toHaveBeenCalledTimes(1);   // unsubscribed
  });

  test('a_new_session_that_becomes_invalid_fires_again', async () => {
    const seen = vi.fn();
    onSessionInvalid(seen);
    answer = async () => detail(401, 'INVALID_SESSION');
    await caught(api('GET', '/api/v1/orders'));
    setCredentialSource({ session: () => ({ token: 'ons_second', membershipId: null }), patient: () => null });
    await caught(api('GET', '/api/v1/orders'));
    expect(seen).toHaveBeenCalledTimes(2);
  });

  test('membership_not_yours_403_fires_the_session_listener', async () => {
    // kills: treating it as an ordinary 403 and keeping the other membership's data on screen
    const seen = vi.fn();
    onSessionInvalid(seen);
    answer = async () => detail(403, 'MEMBERSHIP_NOT_YOURS');
    const err = await caught(api('GET', '/api/v1/orders'));
    expect(seen).toHaveBeenCalledTimes(1);
    expect(kindOf(err)).toBe('forbidden');
  });

  test('membership_not_accepted_403_fires_its_own_listener_not_the_sign_out', async () => {
    const signOut = vi.fn();
    const notAccepted = vi.fn();
    onSessionInvalid(signOut);
    const off = onMembershipNotAccepted(notAccepted);
    answer = async () => detail(403, 'MEMBERSHIP_NOT_ACCEPTED');
    await caught(api('GET', '/api/v1/orders'));
    expect(notAccepted).toHaveBeenCalledTimes(1);
    expect(signOut).not.toHaveBeenCalled();
    off();
  });

  test('an_ordinary_403_does_not_sign_out', async () => {
    const seen = vi.fn();
    onSessionInvalid(seen);
    answer = async () => detail(403, 'ROLE_NOT_ALLOWED');
    await caught(api('GET', '/api/v1/orders'));
    expect(seen).not.toHaveBeenCalled();
  });

  test('patient_session_invalid_fires_only_the_patient_listener', async () => {
    const staff = vi.fn();
    const patient = vi.fn();
    onSessionInvalid(staff);
    onPatientSessionInvalid(patient);
    answer = async () => detail(401, 'PATIENT_SESSION_INVALID');
    await caught(api('GET', '/api/v1/patient/order', { auth: 'patient' }));
    expect(patient).toHaveBeenCalledTimes(1);
    expect(staff).not.toHaveBeenCalled();
  });

  test('a_session_call_without_a_session_fails_locally', async () => {
    setCredentialSource({ session: () => null, patient: () => null });
    const err = await caught(api('GET', '/api/v1/orders'));
    expect(err.status).toBe(401);
    expect(calls).toHaveLength(0);   // nothing sent without a credential
  });

  test('errors_never_reach_the_console', async () => {
    const spies = (['log', 'info', 'warn', 'error', 'debug'] as const).map((m) => vi.spyOn(console, m));
    for (const a of [async () => detail(500, 'INTERNAL_ERROR'), async () => { throw new TypeError('x'); },
      async () => new Response('<html>', { status: 502 }), async () => detail(401, 'INVALID_SESSION')]) {
      answer = a;
      await caught(api('GET', '/api/v1/orders'));
    }
    for (const s of spies) expect(s).not.toHaveBeenCalled();
  });

  test('on_status_reports_the_success_status_and_never_a_refusal', async () => {
    const seen: number[] = [];
    answer = async () => json(200, { payment_id: 'p1' } satisfies { payment_id: string });
    await api('POST', '/api/v1/admin/billing/labs/x/payments', { body: {}, onStatus: (s) => seen.push(s) });
    answer = async () => json(201, { payment_id: 'p2' } satisfies { payment_id: string });
    await api('POST', '/api/v1/admin/billing/labs/x/payments', { body: {}, onStatus: (s) => seen.push(s) });
    answer = async () => detail(409, 'PAYMENT_REFERENCE_CONFLICT');
    await caught(api('POST', '/api/v1/admin/billing/labs/x/payments', { body: {}, onStatus: (s) => seen.push(s) }));
    expect(seen).toEqual([200, 201]);
  });
});
