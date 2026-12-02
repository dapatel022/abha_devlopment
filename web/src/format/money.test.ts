import { describe, expect, test } from 'vitest';
import { formatPaise, parseRupeesToPaise } from './money';

describe('money', () => {
  test('formats_integer_paise_in_indian_grouping', () => {
    expect(formatPaise(123456789)).toBe('₹12,34,567.89');
    expect(formatPaise(-2500)).toBe('−₹25.00');            // U+2212 minus
    expect(formatPaise(0)).toBe('₹0.00');
    expect(formatPaise(5)).toBe('₹0.05');
    expect(formatPaise(99999)).toBe('₹999.99');
    expect(formatPaise(100000)).toBe('₹1,000.00');
    expect(formatPaise(10000000)).toBe('₹1,00,000.00');
    expect(formatPaise(1000000000)).toBe('₹1,00,00,000.00');
  });

  test('refuses_non_integer_paise', () => {
    expect(() => formatPaise(12.5)).toThrow();             // kills: silently rounding a non-integer amount
    expect(() => formatPaise(Number.NaN)).toThrow();
  });

  test('parses_typed_rupees_by_string_arithmetic', () => {
    expect(parseRupeesToPaise('0.29')).toBe(29);           // kills: parseFloat(x) * 100 (gives 28.999…)
    expect(parseRupeesToPaise('1.1')).toBe(110);
    expect(parseRupeesToPaise('4.35')).toBe(435);          // 4.35 * 100 = 434.99999999999994 in floating point
    expect(parseRupeesToPaise('12')).toBe(1200);
    expect(parseRupeesToPaise(' ₹1,23,456.70 ')).toBe(12345670);
    expect(parseRupeesToPaise('0')).toBe(0);
  });

  test('refuses_what_is_not_an_amount', () => {
    expect(() => parseRupeesToPaise('12.345')).toThrow('at most 2 decimals');
    for (const bad of ['', 'abc', '-5', '1e3', '12.', '.5', '1.2.3', '12,34.5x', '0x10']) {
      expect(() => parseRupeesToPaise(bad)).toThrow();
    }
    expect(() => parseRupeesToPaise('99999999999999999')).toThrow();   // beyond a safe integer of paise
  });
});
