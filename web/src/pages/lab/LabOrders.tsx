/**
 * The lab's incoming orders (`/lab/orders`; plan WEB A15; GET /api/v1/lab/orders — backend/app/orders/router_lab.py,
 * newest first, audited as a list read). A status filter (the route's own `status` query), urgency in words + icon,
 * pages of 50 by the server's offset, a link to each order (ids only in the address), the counter, and the finder for
 * one of the lab's own reports by id.
 */
import { useState } from 'react';
import { Link } from 'react-router';
import { api } from '../../api/client';
import { withQuery } from '../../api/path';
import type { OrderStatus, Schemas } from '../../api/types';
import { LT } from '../../text/lab';
import { STATUS_TEXT } from '../../text/statuses';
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
/** The states an order is in while it is at a lab (filter choices). */
const FILTERS: OrderStatus[] = ['SENT', 'ACCEPTED', 'SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY', 'COMPLETED',
  'CLOSED_NOT_PERFORMED'];

export default function LabOrders({ title }: { title: string }) {
  const [status, setStatus] = useState<OrderStatus | ''>('');
  const [offset, setOffset] = useState(0);
  const list = useApi<Schemas['LabOrderPage']>((signal) => api('GET', withQuery('/api/v1/lab/orders',
    { status: status || undefined, limit: LIMIT, offset }), { signal }), [status, offset]);
  const total = list.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / LIMIT));
  const page = Math.floor(offset / LIMIT) + 1;
  return (
    <PageFrame title={title}>
      <div className="toolbar">
        <label>{T.filter}{' '}
          <select value={status} onChange={(e) => { setOffset(0); setStatus(e.target.value as OrderStatus | ''); }}>
            <option value="">{T.all}</option>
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
              <thead><tr>{[T.cols.patient, T.cols.tests, T.cols.status, T.cols.urgency, T.cols.sent, T.cols.open]
                .map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
              <tbody>{data.items.map((o) => (
                <tr key={o.id}>
                  <td><PersonName name={o.patient_name} /></td>
                  <td>{o.tests.map((c, i) => <span key={c}>{i > 0 ? ', ' : ''}<TestName code={c} /></span>)}</td>
                  <td><StatusBadge status={o.status} /></td>
                  <td><UrgencyBadge urgency={o.urgency} /></td>
                  <td>{o.sent_at ? <IndiaTime iso={o.sent_at} /> : '—'}</td>
                  <td><Link to={`/lab/orders/${o.id}`} aria-label={T.open(o.patient_name)}>{T.cols.open}</Link></td>
                </tr>
              ))}</tbody>
            </table></div>
            <p className="pager">
              {T.pages(total, page, pages)}{' '}
              <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LIMIT))}>{T.previous}</button>{' '}
              <button type="button" disabled={offset + LIMIT >= total} onClick={() => setOffset(offset + LIMIT)}>{T.next}</button>
            </p>
          </>
        )}
      </StateView>
      <FindReport />
    </PageFrame>
  );
}
