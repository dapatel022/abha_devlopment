/**
 * The clinic's orders (plan WEB A10; GET /api/v1/orders, backend/app/orders/router.py:list_orders). Read on open and
 * on "Refresh" only — never on focus or a timer (WD-5). On open, one `?critical=true&limit=1` read gives the number of
 * unacknowledged critical results at once (a heading inside an alert). Status, urgency and the critical mark are
 * colour + icon + words.
 */
import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { api } from '../../api/client';
import { withQuery } from '../../api/path';
import type { Schemas } from '../../api/types';
import { formatOrderCode } from '../../format/codes';
import { ATTENTION_TEXT } from '../../text/attention';
import { TEXT } from '../../text/en';
import { Badge } from '../../ui/Badge';
import { IndiaTime } from '../../ui/IndiaTime';
import { PageFrame } from '../../ui/PageFrame';
import { PersonName } from '../../ui/PersonName';
import { StateView } from '../../ui/StateView';
import { StatusBadge } from '../../ui/StatusBadge';
import { UrgencyBadge } from '../../ui/UrgencyBadge';
import { useApi } from '../../ui/useApi';
import { useReportCriticalOpen } from '../../shell/criticalOpen';

type OrderPage = Schemas['OrderPage'];
const PAGE = 50;
/** The API refuses an offset above 10 000 (backend/app/orders/router.py:list_orders). */
const MAX_OFFSET = 10_000;
const T = TEXT.orders;

export default function OrdersList({ title }: { title: string }) {
  // The shell's banner links here with `?critical=1` (plan WEB C2): the list opens on the critical orders.
  const [params] = useSearchParams();
  const askedCritical = params.get('critical') === '1';
  const [criticalOnly, setCriticalOnly] = useState(askedCritical);
  const [offset, setOffset] = useState(0);
  useEffect(() => {
    if (askedCritical) { setCriticalOnly(true); setOffset(0); }
  }, [askedCritical, params]);
  const critical = useApi<OrderPage>((signal) => api<OrderPage>('GET', '/api/v1/orders?critical=true&limit=1',
    { signal }), [], { isEmpty: () => false });
  const list = useApi<OrderPage>((signal) => api<OrderPage>('GET',
    withQuery('/api/v1/orders', { critical: criticalOnly ? true : undefined, limit: PAGE, offset }), { signal }),
  [criticalOnly, offset], { isEmpty: (d) => d.items.length === 0 && d.total === 0 });
  const criticalTotal = critical.data?.total ?? 0;
  // The idle warning says a critical result keeps escalating after a sign-out while this list shows one (UX-27).
  useReportCriticalOpen(criticalTotal > 0);

  // After a refresh the page may lie past the end (others acknowledged, orders moved): step back to the last page
  // that has rows, never show "no orders" while there are some (API-9).
  const data = list.data;
  useEffect(() => {
    if (!data || data.items.length > 0 || data.total === 0 || offset === 0) return;
    setOffset(Math.min(Math.floor((data.total - 1) / PAGE) * PAGE, MAX_OFFSET));
  }, [data, offset]);

  const refresh = () => { critical.reload(); list.reload(); };

  return (
    <PageFrame title={title}>
      {/* UX2-20: not a live region — the shell's banner already announces the count when it rises (said once). */}
      {criticalTotal > 0 ? (
        <div className="notice tone-critical critical-count">
          <h2><Badge text={{ label: T.criticalCount(criticalTotal), icon: 'critical', tone: 'critical' }} /></h2>
          <p>{T.criticalCountHint}</p>
        </div>
      ) : null}
      <div className="toolbar">
        <Link className="button primary" to="/orders/new">{T.newOrder}</Link>
        <label>
          <input type="checkbox" checked={criticalOnly}
            onChange={(e) => { setCriticalOnly(e.target.checked); setOffset(0); }} /> {T.criticalOnly}
        </label>
        <button type="button" onClick={refresh}>{T.refresh}</button>
      </div>
      <StateView result={list} empty={(
        <p>{criticalOnly ? T.emptyCritical : T.empty} {criticalOnly ? null : <Link to="/orders/new">{T.newOrder}</Link>}</p>
      )}>
        {(page) => {
          const pages = Math.max(1, Math.ceil(page.total / PAGE));
          const current = Math.floor(page.offset / PAGE) + 1;
          return (
            <>
              <div className="table-wrap"><table className="orders">
                <caption className="sr-only">{T.listCaption}</caption>
                <thead>
                  <tr>
                    <th scope="col">{T.columns.ref}</th><th scope="col">{T.columns.patient}</th>
                    <th scope="col">{T.columns.doctor}</th><th scope="col">{T.columns.status}</th>
                    <th scope="col">{T.columns.urgency}</th><th scope="col">{T.columns.lab}</th>
                    <th scope="col">{T.columns.created}</th><th scope="col">{T.columns.attention}</th>
                  </tr>
                </thead>
                <tbody>
                  {page.items.map((o) => (
                    <tr key={o.id} className={o.critical_unacknowledged ? 'row-critical' : undefined}>
                      <td><Link to={`/orders/${o.id}`}><span className="mono">{formatOrderCode(o.short_ref)}</span></Link></td>
                      <td><PersonName name={o.patient_name} /></td>
                      <td>{o.doctor ? <PersonName name={o.doctor.full_name} /> : '—'}</td>
                      <td><StatusBadge status={o.status} /></td>
                      <td><UrgencyBadge urgency={o.urgency} /></td>
                      <td>{o.lab ? <span dir="auto">{o.lab.name}</span> : <span className="muted">{T.noLab}</span>}</td>
                      <td><IndiaTime iso={o.created_at} /></td>
                      <td>
                        {o.critical_unacknowledged
                          ? <Badge text={{ label: T.criticalMark, icon: 'critical', tone: 'critical' }} /> : null}
                        {o.attention && !(o.attention === 'CRITICAL_RESULT' && o.critical_unacknowledged)
                          ? <span>{ATTENTION_TEXT[o.attention]}</span> : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
              <nav aria-label={T.listCaption} className="pager">
                <p>{T.pages(page.total, current, pages)}</p>
                <button type="button" disabled={current <= 1} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
                  {T.previous}
                </button>
                <button type="button" disabled={current >= pages || offset + PAGE > MAX_OFFSET}
                  onClick={() => setOffset(offset + PAGE)}>
                  {T.next}
                </button>
              </nav>
            </>
          );
        }}
      </StateView>
    </PageFrame>
  );
}
