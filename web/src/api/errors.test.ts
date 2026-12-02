import { describe, expect, test } from 'vitest';
import { ApiError, kindOf, recoveryFor } from './errors';

const e = (status: number, code = 'X') => new ApiError(status, code, 'm', null);

describe('errors', () => {
  test('every_status_has_its_kind', () => {
    expect(kindOf(e(401))).toBe('auth');
    expect(kindOf(e(403))).toBe('forbidden');
    expect(kindOf(e(404))).toBe('not_found');
    expect(kindOf(e(410))).toBe('gone');
    expect(kindOf(e(409))).toBe('conflict');
    expect(kindOf(e(422))).toBe('validation');
    expect(kindOf(e(400))).toBe('validation');
    expect(kindOf(e(413))).toBe('too_large');
    expect(kindOf(e(429))).toBe('rate');
    expect(kindOf(e(500))).toBe('server');
    expect(kindOf(e(502))).toBe('server');
    expect(kindOf(e(503))).toBe('server');
    expect(kindOf(e(0, 'NETWORK_ERROR'))).toBe('network');
    expect(kindOf(e(0, 'TIMEOUT'))).toBe('network');
    // An answer the client could not read is the server's fault, whatever its status (kills: 200 → "ok-ish" kinds).
    expect(kindOf(e(200, 'BAD_RESPONSE'))).toBe('server');
    expect(kindOf(e(405))).toBe('server');
  });

  test('conflict_is_classified_reload', () => {
    // A 409 ORDER_STATE_CONFLICT means the screen is stale: re-read, never retry the same write blindly.
    expect(recoveryFor(e(409, 'ORDER_STATE_CONFLICT'))).toBe('reload');
    expect(recoveryFor(e(0, 'TIMEOUT'))).toBe('retry');
    expect(recoveryFor(e(503))).toBe('retry');
    expect(recoveryFor(e(401, 'INVALID_SESSION'))).toBe('sign_in');
    expect(recoveryFor(e(429))).toBe('wait');
    expect(recoveryFor(e(422))).toBe('none');
    expect(recoveryFor(e(403))).toBe('none');
  });

  test('api_error_carries_status_code_field_and_message', () => {
    const err = new ApiError(422, 'VALIDATION_ERROR', 'Request is not valid', 'patient.phone');
    expect(err).toBeInstanceOf(Error);
    expect(err.status).toBe(422);
    expect(err.code).toBe('VALIDATION_ERROR');
    expect(err.field).toBe('patient.phone');
    expect(err.message).toBe('Request is not valid');
    expect(err.name).toBe('ApiError');
  });
});
