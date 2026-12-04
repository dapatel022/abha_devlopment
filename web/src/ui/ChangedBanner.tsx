import type { ReactNode } from 'react';
import { formatClockIST } from '../format/time';
import { TEXT } from '../text/en';
import { Icon } from './Icon';

/**
 * "This order changed since HH:MM IST" — shown when a background `/seq` read says the order moved on while the page
 * was open (W-6). It has no close button: the only way on is Reload (a fresh read). A polite status region: React
 * leaves its text alone while `since` is unchanged, so it is announced once per change, not on every render.
 */
export function ChangedBanner({ since, onReload, label = TEXT.changed.thisOrder, reloadLabel = TEXT.changed.reload,
  note, busy = null, children }: {
  since: string; onReload: () => void; label?: string;
  /** Web review r3 (UX3-8): the re-read is on its way — said in the banner, which stays until the answer comes. */
  busy?: string | null;
  /** A reassurance said with the banner (web review r2 Z-3: "Your typed report is kept."). */
  note?: string | null;
  /** The reload button's words (default "Reload"). */
  reloadLabel?: string;
  /** Further re-read buttons (e.g. "Reload results (records your review)") — never a close. */
  children?: ReactNode;
}) {
  return (
    <div className="changed-banner tone-warning" role="status">
      <Icon name="alert" />
      <span>{TEXT.changed.sentence(label, formatClockIST(since))}</span>
      {note ? <span>{note}</span> : null}
      {busy ? <span>{busy}</span> : null}
      <button type="button" onClick={onReload} disabled={Boolean(busy)}>{reloadLabel}</button>
      {children}
    </div>
  );
}
