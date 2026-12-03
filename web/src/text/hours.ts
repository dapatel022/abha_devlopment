/**
 * The opening-hours editor's words (plan W-10), in their own file: the lab's profile (lab chunk) and the lab's joining
 * form (C3, public chunk) both use the editor, and neither should carry the other's strings.
 */
import type { Schemas } from '../api/types';

export type Day = Schemas['OpeningSlot']['day'];

export const DAY_SHORT: Record<Day, string> = {
  MON: 'Mon', TUE: 'Tue', WED: 'Wed', THU: 'Thu', FRI: 'Fri', SAT: 'Sat', SUN: 'Sun',
};
export const DAY_LONG: Record<Day, string> = {
  MON: 'Monday', TUE: 'Tuesday', WED: 'Wednesday', THU: 'Thursday', FRI: 'Friday', SAT: 'Saturday', SUN: 'Sunday',
};

export const HOURS = {
  legend: 'Opening hours',
  hint: 'Times are 24-hour India time, for example 07:00 or 22:30. A closing time earlier than the opening time means '
    + 'the lab stays open past midnight (for example Saturday 22:00 to 06:00 is Saturday night to Sunday morning).',
  day: (row: number) => `Day (row ${row})`,
  opens: (row: number) => `Opens (row ${row})`,
  closes: (row: number) => `Closes (row ${row})`,
  add: 'Add opening times',
  remove: (row: number) => `Remove row ${row}`,
  range: (day: string, opens: string, closes: string) => `${day} ${opens} – ${closes}`,
  overnight: (day: string, opens: string, next: string, closes: string) => `${day} ${opens} – ${next} ${closes} (overnight)`,
  untilMidnight: (day: string, opens: string) => `${day} ${opens} – midnight`,
  errors: {
    none: 'Give at least one opening time.',
    format: 'Write each time as 24-hour hours and minutes, for example 07:00 or 22:30.',
    same: 'Opening and closing times are the same. Change one of them.',
    tooMany: (slots: number) => `These hours make ${slots} time slots once overnight ranges are split at midnight; the `
      + 'network keeps at most 14. Join or remove some rows.',
  },
} as const;
