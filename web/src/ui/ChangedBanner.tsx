import { formatClockIST } from '../format/time';
import { TEXT } from '../text/en';
import { Icon } from './Icon';

/**
 * "This order changed since HH:MM IST" — shown when a background `/seq` read says the order moved on while the page
 * was open (W-6). It has no close button: the only way on is Reload (a fresh read). A polite status region: React
 * leaves its text alone while `since` is unchanged, so it is announced once per change, not on every render.
 */
export function ChangedBanner({ since, onReload, label = TEXT.changed.thisOrder }: {
  since: string; onReload: () => void; label?: string;
}) {
  return (
    <div className="changed-banner tone-warning" role="status">
      <Icon name="alert" />
      <span>{TEXT.changed.sentence(label, formatClockIST(since))}</span>
      <button type="button" onClick={onReload}>{TEXT.changed.reload}</button>
    </div>
  );
}
