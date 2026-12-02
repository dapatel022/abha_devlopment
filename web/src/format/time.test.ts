import { describe, expect, test } from 'vitest';
import { formatClockIST, formatDateOnly, formatIST } from './time';

// `npm test` runs with TZ=America/Los_Angeles: a formatter that uses the browser's zone fails here.
describe('time', () => {
  test('the_test_run_is_not_in_india', () => {
    expect(new Date('2026-12-03T08:35:00Z').getHours()).not.toBe(14);
  });

  test('shows_india_time_with_ist', () => {
    expect(formatIST('2026-12-03T08:35:00Z')).toBe('3 Dec 2026, 14:05 IST');
    expect(formatIST('2026-12-03T08:35:00+00:00')).toBe('3 Dec 2026, 14:05 IST');
    expect(formatIST('2026-12-03T20:00:00.123456+00:00')).toBe('4 Dec 2026, 01:30 IST');   // crosses midnight in India
    expect(formatIST('2026-09-30T18:29:00Z')).toBe('30 Sep 2026, 23:59 IST');              // never "Sept"
  });

  test('a_time_without_a_zone_is_not_guessed', () => {
    expect(formatIST('2026-12-03T08:35:00')).toBe('time not known');   // kills: reading it as browser-local time
    expect(formatIST('garbage')).toBe('time not known');
  });

  test('clock_only', () => {
    expect(formatClockIST('2026-12-03T08:35:00Z')).toBe('14:05 IST');
  });

  test('date_only_fields_are_never_shifted', () => {
    expect(formatDateOnly('2026-12-03')).toBe('3 Dec 2026');   // kills: new Date('2026-12-03') (2 Dec in Los Angeles)
    expect(formatDateOnly('2027-01-01')).toBe('1 Jan 2027');
    expect(formatDateOnly('2026-02-30')).toBe('date not known');
    expect(formatDateOnly('03-12-2026')).toBe('date not known');
  });
});
