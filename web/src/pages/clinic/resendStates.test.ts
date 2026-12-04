// @vitest-environment node
/** Web review r2 (Z-9, API2-2): the web's resend table is the backend's rule — read from the Python itself. */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, test } from 'vitest';
import { RESEND_CHOICE_STATES, RESEND_RESULT_STATES, resendPurpose } from './resendStates';

const STATES = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '..', '..', 'backend', 'app', 'orders', 'states.py');

function setOf(python: string, name: string): Set<string> {
  const body = python.match(new RegExp(`^${name} = frozenset\\(\\{([^}]*)\\}\\)`, 'm'))?.[1] ?? '';
  return new Set([...body.matchAll(/S\.([A-Z_]+)/g)].map((m) => m[1]!));
}

describe('resend states', () => {
  test('the_web_resend_states_match_the_backends_rule', () => {
    const python = readFileSync(STATES, 'utf8');
    const choice = setOf(python, 'PATIENT_MAY_CHOOSE');
    const results = setOf(python, 'WITH_RESULTS');
    expect(choice.size).toBeGreaterThan(0);
    expect(results.size).toBeGreaterThan(0);
    expect(new Set(RESEND_CHOICE_STATES)).toEqual(choice);
    expect(new Set(RESEND_RESULT_STATES)).toEqual(results);
  });

  test('the_one_link_the_route_would_send', () => {
    expect(resendPurpose('SENT', 0)).toBe('CHOICE');
    expect(resendPurpose('ACCEPTED', 0)).toBeNull();
    expect(resendPurpose('SAMPLE_COLLECTED', 0)).toBeNull();
    expect(resendPurpose('IN_TESTING', 0)).toBeNull();
    expect(resendPurpose('IN_TESTING', 1)).toBe('RESULT');
    expect(resendPurpose('REPORT_READY', 1)).toBe('RESULT');
    expect(resendPurpose('COMPLETED', 2)).toBe('RESULT');
    expect(resendPurpose('CANCELLED', 0)).toBeNull();
    expect(resendPurpose('CLOSED_NOT_PERFORMED', 0)).toBeNull();
  });
});
