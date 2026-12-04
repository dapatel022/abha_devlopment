/**
 * The lab's incoming orders (`/lab/orders`; plan WEB A15; GET /api/v1/lab/orders — backend/app/orders/router_lab.py,
 * newest first, audited as a list read). A status filter (the route's own `status` query), urgency in words + icon,
 * pages of 50 by the server's offset, a link to each order (ids only in the address), the counter, and the finder for
 * one of the lab's own reports by id.
 * Web review r2 (Z-5, API2-13): each order's reference; critical (icon + words + a red row edge), overdue and no-doctor
 * marks from the API's own rule (`critical_open`, `overdue`, `no_doctor`); the banner's `?critical=1`, `?overdue=1` and
 * `?status=SENT` open the list filtered by the API (`critical=true`, `overdue=true`, `status`); CANCELLED is a filter;
 * a refresh past the end steps back to the last page; Next stops at the API's offset cap.
 */
import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router';
import { api } from '../../api/client';
import { withQuery } from '../../api/path';
import type { OrderStatus, Schemas } from '../../api/types';
import { formatOrderCode } from '../../format/codes';
import { LT } from '../../text/lab';
import { STATUS_TEXT } from '../../text/statuses';
import { Badge } from '../../ui/Badge';
import { IndiaTime } from '../../ui/IndiaTime';
import { PageFrame } from '../../ui/PageFrame';
import { PersonName } from '../../ui/PersonName';
import { StateView } from '../../ui/StateView';
import { StatusBadge } from '../../ui/StatusBadge';
import { TestName } from '../../ui/TestName';
import { UrgencyBadge } from '../../ui/UrgencyBadge';
import { useApi } from '../../ui/useApi';
import { FindReport } from './OwnReport';

const T = LT.orders;
const LIMIT = 50;
/** The API refuses an offset above 10 000 (backend/app/orders/router_lab.py). */
const MAX_OFFSET = 10_000;
/** The states an order is in while it is at a lab, or was (filter choices; `lab._lab_clauses` lists cancelled ones). */
const FILTERS: OrderStatus[] = ['SENT', 'ACCEPTED', 'SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY', 'COMPLETED',
  'CLOSED_NOT_PERFORMED', 'CANCELLED'];
type Shown = '' | 'critical' | 'overdue' | OrderStatus;

function fromAddress(params: URLSearchParams): Shown {
  if (params.get('critical') === '1') return 'critical';
  if (params.get('overdue') === '1') return 'overdue';
  const status = params.get('status') as OrderStatus | null;
  return status && FILTERS.includes(status) ? status : '';
}

export default function LabOrders({ title }: { title: string }) {
  const [params, setParams] = useSearchParams();
  const shown = fromAddress(params);
  // API3-4: the page offset belongs to ONE filter — a new filter (the select OR a banner link changing the address)
  // starts on its first page, with no read of the old offset first.
  const [paging, setPaging] = useState<{ shown: Shown; offset: number }>({ shown, offset: 0 });
  const offset = paging.shown === shown ? paging.offset : 0;
  const setOffset = (next: number) => setPaging({ shown, offset: next });
  const query = shown === 'critical' ? { critical: true } : shown === 'overdue' ? { overdue: true }
    : { status: shown || undefined };
  const list = useApi<Schemas['LabOrderPage']>((signal) => api('GET', withQuery('/api/v1/lab/orders',
    { ...query, limit: LIMIT, offset }), { signal }), [shown, offset],
  { isEmpty: (d) => d.items.length === 0 && d.total === 0 });
  const total = list.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / LIMIT));
  const page = Math.floor(offset / LIMIT) + 1;
  // A refresh may leave the page past the end (orders moved on): step back to the last page with rows (API2-13).
  const data = list.data;
  useEffect(() => {
    if (!data || data.items.length > 0 || data.total === 0 || offset === 0) return;
    setOffset(Math.min(Math.floor((data.total - 1) / LIMIT) * LIMIT, MAX_OFFSET));
  }, [data, offset]);
  function show(next: Shown) {
    setParams(next === 'critical' ? { critical: '1' } : next === 'overdue' ? { overdue: '1' } : next ? { status: next } : {});
  }
  return (
    <PageFrame title={title}>
      <div className="toolbar">
        <label>{T.filter}{' '}
          <select value={shown} onChange={(e) => show(e.target.value as Shown)}>
            <option value="">{T.all}</option>
            <option value="critical">{T.criticalOnly}</option>
            <option value="overdue">{T.overdueOnly}</option>
            {FILTERS.map((s) => <option key={s} value={s}>{STATUS_TEXT[s].label}</option>)}
          </select>
        </label>{' '}
        <button type="button" onClick={list.reload}>{T.refresh}</button>{' '}
        <Link to="/lab/counter">{T.counterLink}</Link>
      </div>
      <StateView result={list} empty={<p>{T.none}</p>}>
        {(data) => (
          <>
            <div className="table-wrap"><table>
              <caption className="sr-only">{T.caption}</caption>
              <thead><tr>{[T.cols.patient, T.cols.ref, T.cols.tests, T.cols.status, T.cols.urgency, T.cols.sent, T.cols.open]
                .map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
              <tbody>{data.items.map((o) => (
                <tr key={o.id} className={o.critical_open ? 'row-critical' : undefined}>
                  <td><PersonName name={o.patient_name} /></td>
                  <td><span className="mono">{formatOrderCode(o.short_ref)}</span></td>
                  <td>{o.tests.map((c, i) => <span key={c}>{i > 0 ? ', ' : ''}<TestName code={c} /></span>)}</td>
                  <td>
                    <StatusBadge status={o.status} />
                    {o.critical_open ? <> <Badge text={{ label: T.criticalMark, icon: 'critical', tone: 'critical' }} /></> : null}
                    {o.overdue ? <> <Badge text={{ label: T.overdueMark, icon: 'clock', tone: 'warning' }} /></> : null}
                    {o.no_doctor ? <> <Badge text={{ label: T.noDoctorMark, icon: 'info', tone: 'info' }} /></> : null}
                  </td>
                  <td><UrgencyBadge urgency={o.urgency} /></td>
                  <td>{o.sent_at ? <IndiaTime iso={o.sent_at} /> : '—'}</td>
                  <td><Link to={`/lab/orders/${o.id}`} aria-label={T.open(o.patient_name)}>{T.cols.open}</Link></td>
                </tr>
              ))}</tbody>
            </table></div>
            <p className="pager">
              {T.pages(total, page, pages)}{' '}
              <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LIMIT))}>{T.previous}</button>{' '}
              <button type="button" disabled={offset + LIMIT >= total || offset + LIMIT > MAX_OFFSET}
                onClick={() => setOffset(offset + LIMIT)}>{T.next}</button>
            </p>
          </>
        )}
      </StateView>
      <FindReport />
    </PageFrame>
  );
}
