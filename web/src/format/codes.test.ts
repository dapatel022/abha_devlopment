import { describe, expect, test } from 'vitest';
import { formatOrderCode, normaliseOrderCode } from './codes';

describe('order codes', () => {
  test('normalises_like_the_backend', () => {
    // backend/app/orders/patients.py:normalise_code — Crockford base32, 8 characters
    expect(normaliseOrderCode('abcd efgh')).toBe('ABCDEFGH');
    expect(normaliseOrderCode('ABCD-EFG')).toBeNull();
    expect(normaliseOrderCode('ABCD-EFGH')).toBe('ABCDEFGH');
    expect(normaliseOrderCode('oIl0-2345')).toBe('0110' + '2345');   // O→0, I→1, L→1
    expect(normaliseOrderCode('ABCD-EFGU')).toBeNull();               // U is not in the alphabet
    expect(normaliseOrderCode('')).toBeNull();
    expect(normaliseOrderCode('ABCDEFGHJ')).toBeNull();
  });

  test('formats_as_two_groups_of_four', () => {
    expect(formatOrderCode('ABCDEFGH')).toBe('ABCD-EFGH');
    expect(formatOrderCode('ABCD-EFGH')).toBe('ABCD-EFGH');   // short_ref already arrives formatted
  });
});
