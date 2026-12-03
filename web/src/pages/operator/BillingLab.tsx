/**
 * One lab's billing (plan WEB A25a/A25b; backend/app/billing/router_admin.py): its summary (A25b), the money it paid —
 * payments, reversals, TDS holds (A25b) — its plan by whole months and its statements (A25a). Every money write
 * re-reads the summary.
 */
import { useState } from 'react';
import { Link, useParams } from 'react-router';
import { OT } from '../../text/operator';
import { PageFrame } from '../../ui/PageFrame';
import { PlanAssignForm, StatementsList } from './BillingDocuments';
import { LabSummary, PaymentForm, TdsHolds } from './BillingMoney';

export default function BillingLab({ title }: { title: string }) {
  const { id = '' } = useParams<{ id: string }>();
  const [version, setVersion] = useState(0);
  const changed = () => setVersion((v) => v + 1);
  return (
    <PageFrame title={title}>
      <p><Link to={`/operator/members/${id}`} className="mono">{OT.billing.labTitle(id)}</Link></p>
      <LabSummary labId={id} version={version} />
      <PaymentForm labId={id} onDone={changed} />
      <TdsHolds labId={id} onChanged={changed} />
      <PlanAssignForm labId={id} />
      <StatementsList labId={id} version={version} />
    </PageFrame>
  );
}
