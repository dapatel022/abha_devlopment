/**
 * The background banner (plan WEB C2; backend B3 — `GET /api/v1/orders/alert-counts`, `GET /api/v1/lab/orders/
 * alert-counts`). Every 60 s while the tab is visible (`usePoll`: count-only, patient-free, unaudited routes; never
 * keeps the session alive — B4 marks them background on the server, and polls are no activity in the browser).
 * - Clinic people: unacknowledged critical results (a non-dismissable critical box linking to `/orders?critical=1`)
 *   and orders needing attention; an open critical result is reported to the idle warning.
 * - Lab people: new orders, critical results the clinic has not acknowledged, overdue reports.
 * Counts and fixed words only — never a name, a reference or a test. The visible banner is NOT a live region; a
 * visually hidden announcer speaks only when a count RISES (assertive for critical counts, polite for the others).
 * A 401/403/404 stops the poll (a pending member, an operator, a signed-out session).
 */
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import type { Schemas } from '../api/types';
import { TEXT } from '../text/en';
import { Icon } from '../ui/Icon';
import { usePoll } from '../ui/usePoll';
import { useReportCriticalOpen } from './criticalOpen';

const EVERY_MS = 60_000;
const T = TEXT.alerts;

interface Line { key: string; count: number; tone: 'critical' | 'warning' | 'info'; words: string; to: string; link: string }

/** Says each line whose count rose since the last answer; clears the announcer on any other change. */
function useRiseAnnouncer(lines: Line[] | null): { critical: string; other: string } {
  const last = useRef<Map<string, number>>(new Map());
  const [said, setSaid] = useState({ critical: '', other: '' });
  const signature = lines ? lines.map((l) => `${l.key}:${l.count}`).join(',') : null;
  useEffect(() => {
    if (!lines) return;
    const rose = lines.filter((l) => l.count > (last.current.get(l.key) ?? 0));
    last.current = new Map(lines.map((l) => [l.key, l.count]));
    setSaid({
      critical: rose.filter((l) => l.tone === 'critical').map((l) => l.words).join('. '),
      other: rose.filter((l) => l.tone !== 'critical').map((l) => l.words).join('. '),
    });
    // Only a change of the counts matters (the poll's same answer leaves everything as it is).
  }, [signature]);
  return said;
}

function Banner({ lines }: { lines: Line[] }) {
  const said = useRiseAnnouncer(lines);
  const shown = lines.filter((l) => l.count > 0);
  return (
    <>
      <div className="sr-only" role="alert" data-testid="alert-announcer-critical">{said.critical}</div>
      <div className="sr-only" role="status" data-testid="alert-announcer">{said.other}</div>
      {shown.length > 0 ? (
        <section aria-label={T.region} className="alert-banner">
          {shown.map((l) => (
            <div key={l.key} className={`notice tone-${l.tone}`}>
              <Icon name={l.tone === 'critical' ? 'critical' : l.tone === 'warning' ? 'alert' : 'info'} />
              <p><strong>{l.words}</strong></p>
              <Link to={l.to}>{l.link}</Link>
            </div>
          ))}
        </section>
      ) : null}
    </>
  );
}

export function ClinicAlertBanner() {
  const counts = usePoll<Schemas['AlertCounts']>('/api/v1/orders/alert-counts', EVERY_MS, { enabled: true }).data;
  useReportCriticalOpen((counts?.critical_unacknowledged ?? 0) > 0);
  const lines: Line[] | null = counts ? [
    { key: 'critical', count: counts.critical_unacknowledged, tone: 'critical', words: T.critical(counts.critical_unacknowledged),
      to: '/orders?critical=1', link: T.showCritical },
    { key: 'attention', count: counts.attention, tone: 'warning', words: T.attention(counts.attention), to: '/orders',
      link: T.showOrders },
  ] : null;
  return lines ? <Banner lines={lines} /> : null;
}

export function LabAlertBanner() {
  const counts = usePoll<Schemas['LabAlertCounts']>('/api/v1/lab/orders/alert-counts', EVERY_MS, { enabled: true }).data;
  const lines: Line[] | null = counts ? [
    // Web review r2 (Z-5, UX2-6, UX2-20): each line opens the list filtered to what it counts (the API's own filters,
    // the same rule as the counts).
    { key: 'critical', count: counts.critical_open, tone: 'critical', words: T.labCritical(counts.critical_open),
      to: '/lab/orders?critical=1', link: T.showLabCritical },
    { key: 'new', count: counts.new_orders, tone: 'info', words: T.newOrders(counts.new_orders), to: '/lab/orders?status=SENT',
      link: T.showLabNew },
    { key: 'overdue', count: counts.overdue, tone: 'warning', words: T.overdue(counts.overdue), to: '/lab/orders?overdue=1',
      link: T.showLabOverdue },
  ] : null;
  return lines ? <Banner lines={lines} /> : null;
}

/** The banner for the member the person acts for (none for the operator). */
export function AlertBanner({ kind }: { kind: string | null }) {
  if (kind === 'CLINIC') return <ClinicAlertBanner />;
  if (kind === 'LAB') return <LabAlertBanner />;
  return null;
}
