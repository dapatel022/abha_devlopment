import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, test } from 'vitest';
import type { Schemas } from '../api/types';
import { expectNoAxeViolations } from '../test/axe';
import { checkRows, joinOvernight, OpeningHoursEditor, readRow, splitOvernight, type HoursRow } from './OpeningHoursEditor';

type Slot = Schemas['OpeningSlot'];

describe('overnight opening hours (plan W-10: the API needs opens < closes)', () => {
  test('overnight_range_is_saved_as_two_slots', () => {
    // kills: sending opens > closes, which the API refuses (app/members/profile.py OpeningSlot)
    expect(splitOvernight([{ day: 'MON', opens: '22:00', closes: '06:00' }])).toEqual([
      { day: 'MON', opens: '22:00', closes: '23:59' }, { day: 'TUE', opens: '00:00', closes: '06:00' }]);
    for (const slot of splitOvernight([{ day: 'FRI', opens: '21:30', closes: '07:15' }])) {
      expect(slot.opens < slot.closes).toBe(true);
    }
  });

  test('a_day_range_is_one_slot_and_until_midnight_stays_on_its_day', () => {
    expect(splitOvernight([{ day: 'WED', opens: '07:00', closes: '20:00' }])).toEqual([
      { day: 'WED', opens: '07:00', closes: '20:00' }]);
    expect(splitOvernight([{ day: 'WED', opens: '18:00', closes: '00:00' }])).toEqual([
      { day: 'WED', opens: '18:00', closes: '23:59' }]);
  });

  test('sunday_overnight_wraps_to_monday', () => {
    expect(splitOvernight([{ day: 'SUN', opens: '22:00', closes: '06:00' }])).toEqual([
      { day: 'SUN', opens: '22:00', closes: '23:59' }, { day: 'MON', opens: '00:00', closes: '06:00' }]);
    expect(joinOvernight([{ day: 'SUN', opens: '22:00', closes: '23:59' }, { day: 'MON', opens: '00:00', closes: '06:00' }]))
      .toEqual([{ day: 'SUN', opens: '22:00', closes: '06:00' }]);
  });

  test('split_slots_are_shown_as_one_overnight_range', () => {
    // kills: showing "Mon 22:00–23:59, Tue 00:00–06:00"
    const stored: Slot[] = [{ day: 'MON', opens: '07:00', closes: '12:00' }, { day: 'MON', opens: '22:00', closes: '23:59' },
      { day: 'TUE', opens: '00:00', closes: '06:00' }];
    const rows = joinOvernight(stored);
    expect(rows).toEqual([{ day: 'MON', opens: '07:00', closes: '12:00' }, { day: 'MON', opens: '22:00', closes: '06:00' }]);
    expect(readRow(rows[1]!)).toBe('Mon 22:00 – Tue 06:00 (overnight)');
    expect(readRow(rows[0]!)).toBe('Mon 07:00 – 12:00');
    expect(splitOvernight(rows)).toEqual(stored);
  });

  test('a_whole_day_open_lab_is_not_joined_into_a_false_overnight', () => {
    const stored: Slot[] = [{ day: 'MON', opens: '00:00', closes: '23:59' }, { day: 'TUE', opens: '00:00', closes: '23:59' }];
    expect(joinOvernight(stored)).toEqual(stored);
  });

  test('more_than_14_slots_refused_before_saving', () => {
    const rows: HoursRow[] = (['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'] as const).flatMap((day) => [
      { day, opens: '07:00', closes: '12:00' }, { day, opens: '20:00', closes: '02:00' }]);
    // 7 day slots + 7 overnight ranges = 21 slots once split
    expect(checkRows(rows)).toMatch(/at most 14/);
    expect(checkRows(rows.slice(0, 9))).toBeNull();   // 9 rows → 5 + 4×2 = 13 slots
    expect(checkRows([])).toMatch(/at least one/);
    expect(checkRows([{ day: 'MON', opens: '9:00', closes: '9:00' }])).toMatch(/same/);
    expect(checkRows([{ day: 'MON', opens: '24:00', closes: '09:00' }])).toMatch(/24-hour/);
  });
});

function Harness({ initial }: { initial: Slot[] }) {
  const [rows, setRows] = useState<HoursRow[]>(joinOvernight(initial));
  return (
    <>
      <OpeningHoursEditor value={rows} onChange={setRows} />
      <output data-testid="slots">{JSON.stringify(splitOvernight(rows))}</output>
    </>
  );
}

describe('the editor', () => {
  test('typing_22_00_to_06_00_reads_overnight_and_gives_two_slots', async () => {
    const user = userEvent.setup();
    render(<Harness initial={[{ day: 'MON', opens: '07:00', closes: '20:00' }]} />);
    await user.click(screen.getByRole('button', { name: 'Add opening times' }));
    await user.selectOptions(screen.getByLabelText('Day (row 2)'), 'SAT');
    await user.clear(screen.getByLabelText('Opens (row 2)'));
    await user.type(screen.getByLabelText('Opens (row 2)'), '22:00');
    await user.clear(screen.getByLabelText('Closes (row 2)'));
    await user.type(screen.getByLabelText('Closes (row 2)'), '06:00');
    expect(screen.getByText('Sat 22:00 – Sun 06:00 (overnight)')).toBeInTheDocument();
    expect(JSON.parse(screen.getByTestId('slots').textContent ?? '[]')).toEqual([
      { day: 'MON', opens: '07:00', closes: '20:00' }, { day: 'SAT', opens: '22:00', closes: '23:59' },
      { day: 'SUN', opens: '00:00', closes: '06:00' }]);
    await user.click(screen.getByRole('button', { name: 'Remove row 1' }));
    expect(screen.queryByText('Mon 07:00 – 20:00')).toBeNull();
    await expectNoAxeViolations(document.body);
  });
});
