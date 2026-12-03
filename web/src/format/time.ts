/**
 * The API speaks UTC (ISO 8601 with an offset); screens show India time with "IST". India has no daylight saving,
 * so IST is UTC+05:30 all year — computed here instead of asking the browser's zone (tests run in Los Angeles).
 * Date-only fields ("2026-12-03") are formatted from their digits and never pass through a Date.
 */
import { TEXT } from '../text/en';

// The words live in the text catalogue (translatable — web review r1, UX-30); the arithmetic stays here.
const MONTHS = TEXT.time.months;
const IST_OFFSET_MS = 330 * 60_000;
const WITH_ZONE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})$/i;
export const TIME_NOT_KNOWN = TEXT.time.timeNotKnown;
export const DATE_NOT_KNOWN = TEXT.time.dateNotKnown;

function istParts(iso: string): Date | null {
  if (!WITH_ZONE.test(iso)) return null;
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return null;
  return new Date(ms + IST_OFFSET_MS);   // read with getUTC*: the wall clock in India
}

const two = (n: number) => String(n).padStart(2, '0');

export function formatIST(iso: string): string {
  const d = istParts(iso);
  if (!d) return TIME_NOT_KNOWN;
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}, ${two(d.getUTCHours())}:${two(d.getUTCMinutes())} IST`;
}

export function formatClockIST(iso: string): string {
  const d = istParts(iso);
  if (!d) return TIME_NOT_KNOWN;
  return `${two(d.getUTCHours())}:${two(d.getUTCMinutes())} IST`;
}

export function formatDateOnly(d: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(d);
  if (!m) return DATE_NOT_KNOWN;
  const [y, mo, da] = [Number(m[1]), Number(m[2]), Number(m[3])];
  const daysInMonth = new Date(Date.UTC(y, mo, 0)).getUTCDate();
  if (mo < 1 || mo > 12 || da < 1 || da > daysInMonth) return DATE_NOT_KNOWN;
  return `${da} ${MONTHS[mo - 1]} ${y}`;
}

/** Today's date in India ("2026-12-03"), whatever the device's own zone (for date fields' `max`). */
export function todayInIndia(now: number = Date.now()): string {
  const d = new Date(now + IST_OFFSET_MS);
  return `${d.getUTCFullYear()}-${two(d.getUTCMonth() + 1)}-${two(d.getUTCDate())}`;
}

/** A date-only string moved by whole days ("2026-12-03", -366 → "2025-12-02"). */
export function shiftDate(date: string, days: number): string {
  const [y, m, d] = date.split('-').map(Number) as [number, number, number];
  const t = new Date(Date.UTC(y, m - 1, d + days));
  return `${t.getUTCFullYear()}-${two(t.getUTCMonth() + 1)}-${two(t.getUTCDate())}`;
}
