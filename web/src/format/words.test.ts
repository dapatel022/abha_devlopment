import { describe, expect, test } from 'vitest';
import { numberInWords, paiseInWords } from './words';

describe('amounts in words (web review r1, UX-13)', () => {
  test.each([
    [0, 'zero'], [7, 'seven'], [42, 'forty-two'], [100, 'one hundred'], [105, 'one hundred and five'],
    [1180, 'one thousand one hundred and eighty'], [1005, 'one thousand and five'],
    [117882, 'one lakh seventeen thousand eight hundred and eighty-two'], [100000, 'one lakh'],
    [2_35_00_000, 'two crore thirty-five lakh'], [10_00_00_000, 'ten crore'],
  ])('%s', (n, words) => { expect(numberInWords(n)).toBe(words); });

  test('paise', () => {
    expect(paiseInWords(11788200)).toBe('one lakh seventeen thousand eight hundred and eighty-two rupees');
    expect(paiseInWords(118000)).toBe('one thousand one hundred and eighty rupees');
    expect(paiseInWords(150)).toBe('one rupee and fifty paise');
    expect(paiseInWords(5)).toBe('zero rupees and five paise');
  });
});
