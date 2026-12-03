/**
 * One order at the lab (`/lab/orders/:id`). Task A17 builds its results half: the critical box, the overdue marker,
 * every report in the server's order (the lab's own whole, another lab's withdrawn one as a marker), corrections and
 * withdrawals of the lab's CURRENT reports, and "not performed" for every pending test. Task A15 adds the order's own
 * actions and details; A16 the report form.
 * Reads: GET /api/v1/lab/orders/{id} and GET /api/v1/lab/orders/{id}/results — a lab's results read never clears the
 * clinic's flags (backend/app/results/service.py record_results_view: only a clinic person's read is a review).
 */
import { useParams } from 'react-router';
import { api } from '../../api/client';
import { apiPath, isUuid } from '../../api/path';
import type { LabOrderOutB7 } from '../../api/b7-types';
import type { Schemas } from '../../api/types';
import { formatDateOnly } from '../../format/time';
import { useSession } from '../../auth/SessionProvider';
import { LT } from '../../text/lab';
import { TEXT } from '../../text/en';
import { NOT_PERFORMED_REASON_TEXT } from '../../text/reasons';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { LabAlertBox, OverdueMarker } from './LabAlertBox';
import { LabReportView } from './LabReportView';
import { PendingTests, ReportActions } from './ReportActions';

const R = LT.reports;
/** Pending tests may be marked not performed once there is a sample (service.mark_not_performed). */
const NOT_PERFORMED_STATES = new Set<Schemas['OrderStatus']>(['SAMPLE_COLLECTED', 'IN_TESTING', 'REPORT_READY']);

export function LabResults({ order, results, ownLabId, onChanged }: {
  order: LabOrderOutB7; results: Schemas['ResultsOut']; ownLabId: string; onChanged: () => void;
}) {
  const names = Object.fromEntries(order.tests.map((t) => [t.code, t.name]));
  return (
    <section aria-labelledby="lab-results">
      <h2 id="lab-results">{R.title}</h2>
      {results.reports.length === 0 ? <p>{R.none}</p> : results.reports.map((r) => (
        <LabReportView key={r.id} report={r} ownLabId={ownLabId} orderId={order.id} testNames={names}
          actions={r.lab.id === ownLabId ? <ReportActions orderId={order.id} report={r} onChanged={onChanged} /> : null} />
      ))}
      {results.tests_not_performed.length > 0 ? (
        <>
          <h3>{R.notPerformedTitle}</h3>
          <ul>{results.tests_not_performed.map((n) => (
            <li key={n.code}>{R.notPerformedRow(names[n.code] ?? n.code, NOT_PERFORMED_REASON_TEXT[n.reason],
              formatDateOnly(n.at.slice(0, 10)))}{n.note ? <> — <span className="muted">{R.yourNote}: </span><span dir="auto">{n.note}</span></> : null}</li>
          ))}</ul>
        </>
      ) : null}
      {NOT_PERFORMED_STATES.has(order.status) ? (
        <PendingTests orderId={order.id} pending={results.tests_pending} testNames={names} onChanged={onChanged} />
      ) : null}
    </section>
  );
}

export default function LabOrder({ title }: { title: string }) {
  const { id = '' } = useParams<{ id: string }>();
  const valid = isUuid(id);
  const { membership } = useSession();
  const ownLabId = membership?.member_id ?? '';
  const order = useApi<LabOrderOutB7 | null>((signal) => (valid
    ? api<LabOrderOutB7>('GET', apiPath`/api/v1/lab/orders/${id}`, { signal }) : Promise.resolve(null)), [id],
  { isEmpty: (d) => d === null });
  const results = useApi<Schemas['ResultsOut'] | null>((signal) => (valid
    ? api<Schemas['ResultsOut']>('GET', apiPath`/api/v1/lab/orders/${id}/results`, { signal }) : Promise.resolve(null)),
  [id], { isEmpty: (d) => d === null });
  const reload = () => { order.reload(); results.reload(); };
  return (
    <PageFrame title={title}>
      <StateView result={order} errorText={{ not_found: TEXT.notFound.title }} empty={<p>{TEXT.notFound.title}</p>}>
        {(o) => (o ? (
          <>
            <LabAlertBox orderId={o.id} alert={o.critical_alert} onChanged={reload} />
            <OverdueMarker overdue={o.overdue} />
            <StateView result={results}>
              {(r) => (r ? <LabResults order={o} results={r} ownLabId={ownLabId} onChanged={reload} /> : null)}
            </StateView>
          </>
        ) : null)}
      </StateView>
    </PageFrame>
  );
}
