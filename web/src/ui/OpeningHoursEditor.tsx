/**
 * A lab's opening hours (plan WEB A18, W-10 — no backend change). The API's `OpeningSlot` needs `opens < closes`,
 * `HH:MM` ≤ 23:59 and at most 14 slots (backend/app/members/profile.py OpeningSlot / OpeningHours). A person types an
 * overnight range as one row ("Sat 22:00 to 06:00"); it is stored as TWO slots — `SAT 22:00–23:59` and
 * `SUN 00:00–06:00` — and such pairs are joined again for display ("Sat 22:00 – Sun 06:00 (overnight)").
 */
import type { Schemas } from '../api/types';
import { DAY_LONG, DAY_SHORT, HOURS, type Day } from '../text/hours';

type Slot = Schemas['OpeningSlot'];
/** One row as a person sees it: `closes` ≤ `opens` means the range runs past midnight into the next day. */
export interface HoursRow { day: Day; opens: string; closes: string }

export const DAYS: readonly Day[] = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN'];
const MAX_SLOTS = 14;
const LAST_MINUTE = '23:59';
const MIDNIGHT = '00:00';
const TIME = /^([01]?[0-9]|2[0-3]):([0-5][0-9])$/;

function nextDay(day: Day): Day {
  return DAYS[(DAYS.indexOf(day) + 1) % DAYS.length] as Day;
}

/** "7:05" → "07:05"; anything that is not a 24-hour time → null. */
export function normaliseTime(text: string): string | null {
  const m = TIME.exec(text.trim());
  return m ? `${(m[1] ?? '').padStart(2, '0')}:${m[2]}` : null;
}

/** Rows → the API's slots, in row order; an overnight row becomes two slots (day N up to 23:59, day N+1 from 00:00). */
export function splitOvernight(rows: readonly HoursRow[]): Slot[] {
  const out: Slot[] = [];
  for (const row of rows) {
    const opens = normaliseTime(row.opens) ?? row.opens;
    const closes = normaliseTime(row.closes) ?? row.closes;
    if (closes > opens) {
      out.push({ day: row.day, opens, closes });
    } else if (closes === MIDNIGHT) {
      out.push({ day: row.day, opens, closes: LAST_MINUTE });      // "until midnight": no slot on the next day
    } else {
      out.push({ day: row.day, opens, closes: LAST_MINUTE }, { day: nextDay(row.day), opens: MIDNIGHT, closes });
    }
  }
  return out;
}

/**
 * The API's slots → rows: a slot ending at 23:59 followed (anywhere in the list) by the next day's slot starting at
 * 00:00 is one overnight row. A slot that is the whole day (00:00–23:59) is never joined, so a lab open round the clock
 * is not read as "Mon 00:00 – Tue 23:59".
 */
export function joinOvernight(slots: readonly Slot[]): HoursRow[] {
  const used = new Set<number>();
  const rows: HoursRow[] = [];
  slots.forEach((slot, i) => {
    if (used.has(i)) return;
    if (slot.closes === LAST_MINUTE && slot.opens !== MIDNIGHT) {
      const j = slots.findIndex((s, k) => !used.has(k) && k !== i && s.day === nextDay(slot.day)
        && s.opens === MIDNIGHT && s.closes !== LAST_MINUTE);
      if (j !== -1) {
        used.add(j);
        rows.push({ day: slot.day, opens: slot.opens, closes: (slots[j] as Slot).closes });
        used.add(i);
        return;
      }
    }
    used.add(i);
    rows.push({ day: slot.day, opens: slot.opens, closes: slot.closes });
  });
  return rows;
}

/** One row in words: "Mon 07:00 – 20:00" or "Sat 22:00 – Sun 06:00 (overnight)". */
export function readRow(row: HoursRow): string {
  const opens = normaliseTime(row.opens);
  const closes = normaliseTime(row.closes);
  if (!opens || !closes) return '';
  if (closes > opens) return HOURS.range(DAY_SHORT[row.day], opens, closes);
  if (closes === MIDNIGHT) return HOURS.untilMidnight(DAY_SHORT[row.day], opens);
  return HOURS.overnight(DAY_SHORT[row.day], opens, DAY_SHORT[nextDay(row.day)], closes);
}

/** What stops these rows being saved, in words — or null. Checked BEFORE any request (the API would refuse them). */
export function checkRows(rows: readonly HoursRow[]): string | null {
  if (rows.length === 0) return HOURS.errors.none;
  for (const row of rows) {
    const opens = normaliseTime(row.opens);
    const closes = normaliseTime(row.closes);
    if (!opens || !closes) return HOURS.errors.format;
    if (opens === closes) return HOURS.errors.same;
  }
  const slots = splitOvernight(rows).length;
  return slots > MAX_SLOTS ? HOURS.errors.tooMany(slots) : null;
}

export function OpeningHoursEditor({ value, onChange, error }: {
  value: HoursRow[]; onChange: (rows: HoursRow[]) => void; error?: string | null;
}) {
  const set = (i: number, patch: Partial<HoursRow>) => onChange(value.map((r, k) => (k === i ? { ...r, ...patch } : r)));
  return (
    <fieldset className={error ? 'field has-error' : 'field'}>
      <legend>{HOURS.legend}</legend>
      <p className="hint">{HOURS.hint}</p>
      <ul className="plain-list">
        {value.map((row, i) => {
          const n = i + 1;
          return (
            // Rows have no id of their own: the index is their identity while editing.
            <li key={i} className="toolbar">
              <label>{HOURS.day(n)}{' '}
                <select value={row.day} onChange={(e) => set(i, { day: e.target.value as Day })}>
                  {DAYS.map((d) => <option key={d} value={d}>{DAY_LONG[d]}</option>)}
                </select>
              </label>{' '}
              <label>{HOURS.opens(n)}{' '}
                <input inputMode="numeric" size={5} maxLength={5} value={row.opens}
                  onChange={(e) => set(i, { opens: e.target.value })} />
              </label>{' '}
              <label>{HOURS.closes(n)}{' '}
                <input inputMode="numeric" size={5} maxLength={5} value={row.closes}
                  onChange={(e) => set(i, { closes: e.target.value })} />
              </label>{' '}
              <span className="muted">{readRow(row)}</span>{' '}
              <button type="button" onClick={() => onChange(value.filter((_, k) => k !== i))}>{HOURS.remove(n)}</button>
            </li>
          );
        })}
      </ul>
      <button type="button" onClick={() => onChange([...value, { day: 'MON', opens: '', closes: '' }])}>{HOURS.add}</button>
      {error ? <p className="field-error" role="alert">{error}</p> : null}
    </fieldset>
  );
}
