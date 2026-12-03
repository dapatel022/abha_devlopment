/**
 * One lab's billing (plan WEB A25a; backend/app/billing/router_admin.py): its plan by whole months and its statements.
 * Task A25b adds its summary, payments, reversals and TDS holds.
 */
import { Link, useParams } from 'react-router';
import { OT } from '../../text/operator';
import { PageFrame } from '../../ui/PageFrame';
import { PlanAssignForm, StatementsList } from './BillingDocuments';

export default function BillingLab({ title }: { title: string }) {
  const { id = '' } = useParams<{ id: string }>();
  return (
    <PageFrame title={title}>
      <p><Link to={`/operator/members/${id}`} className="mono">{OT.billing.labTitle(id)}</Link></p>
      <PlanAssignForm labId={id} />
      <StatementsList labId={id} />
    </PageFrame>
  );
}
