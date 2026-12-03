/**
 * The operator's support view of one order (plan WEB C4; backend B6 — `GET /api/v1/admin/orders/{id}`,
 * backend/app/orders/router_admin.py, audited `order.support_viewed`): ids, states, times and the timeline only —
 * never the patient, the tests, notes or prices (the route sends none, and this page draws only the fields it names).
 * Members are shown by id with a link to their page. Read once on open (and on Refresh); never polled.
 */
import { Link, useParams } from 'react-router';
import { api } from '../../api/client';
import { apiPath, isUuid } from '../../api/path';
import { formatIST } from '../../format/time';
import { ATTENTION_TEXT } from '../../text/attention';
import { CO } from '../../text/clinicOrder';
import { OT, type Op } from '../../text/operator';
import { STATUS_TEXT } from '../../text/statuses';
import { TEXT } from '../../text/en';
import { Icon } from '../../ui/Icon';
import { OrderReference } from '../../ui/OrderCode';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { StatusBadge } from '../../ui/StatusBadge';
import { useApi } from '../../ui/useApi';

const S = OT.support;
type Support = Op['SupportOrder'];

function MemberLink({ id }: { id: string | null }) {
  if (!id) return <span className="muted">{S.none}</span>;
  return <Link className="mono" to={`/operator/members/${id}`}>{id}</Link>;
}

function Critical({ a }: { a: NonNullable<Support['critical_alert']> }) {
  const open = a.acknowledged_at === null && !a.closed_reason;
  return (
    <section aria-labelledby="support-critical" role={open ? 'alert' : undefined}
      className={`notice tone-${open ? 'critical' : 'ok'}`}>
      <Icon name={open ? 'critical' : 'check'} />
      <div>
        <h2 id="support-critical">{S.criticalTitle}</h2>
        <p>{S.criticalRaised}: {formatIST(a.raised_at)} · {S.criticalDue}: {formatIST(a.escalate_due_at)}
          {a.escalated_at ? <> · {S.criticalEscalated}: {formatIST(a.escalated_at)} ({S.criticalEscalatedTo(a.escalated_to)})</> : null}</p>
        <p>{a.acknowledged_at ? `${S.criticalAck(a.acknowledged_role)}: ${formatIST(a.acknowledged_at)}`
          : a.closed_reason ? S.criticalClosed(a.closed_reason) : S.criticalOpen}</p>
        {open && a.escalation_reached_nobody ? <p><strong>{S.criticalNobody}</strong></p> : null}
        {a.no_doctor ? <p>{S.criticalNoDoctor}</p> : null}
      </div>
    </section>
  );
}

function View({ o }: { o: Support }) {
  const events = [...o.events].sort((x, y) => x.seq - y.seq);
  return (
    <>
      <p className="hint">{S.noPatient}</p>
      <dl className="facts">
        <dt>{S.facts.ref}</dt><dd><OrderReference value={o.short_ref} /></dd>
        <dt>{S.facts.id}</dt><dd className="mono">{o.id}</dd>
        <dt>{S.facts.status}</dt><dd data-testid="support-status"><StatusBadge status={o.status} /></dd>
        <dt>{S.facts.changed}</dt><dd>{formatIST(o.status_changed_at)}</dd>
        <dt>{S.facts.kind}</dt><dd>{S.kinds[o.order_kind] ?? o.order_kind}</dd>
        <dt>{S.facts.door}</dt><dd>{CO.doors[o.door] ?? o.door}</dd>
        <dt>{S.facts.created}</dt><dd>{formatIST(o.created_at)}</dd>
        <dt>{S.facts.attention}</dt><dd>{o.attention ? ATTENTION_TEXT[o.attention] : S.none}</dd>
        <dt>{S.facts.sender}</dt><dd><MemberLink id={o.sender_member_id} /></dd>
        <dt>{S.facts.clinic}</dt><dd><MemberLink id={o.clinic_member_id} /></dd>
        <dt>{S.facts.lab}</dt><dd><MemberLink id={o.lab_member_id} /></dd>
      </dl>
      {o.critical_alert ? <Critical a={o.critical_alert} /> : null}
      <div className="table-wrap"><table>
        <caption>{S.sendsTitle}</caption>
        <thead><tr>{Object.values(S.sCols).map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
        <tbody>
          {o.sends.map((s) => (
            <tr key={s.seq_no}>
              <td>{s.seq_no}</td><td><MemberLink id={s.lab_member_id} /></td><td>{formatIST(s.sent_at)}</td>
              <td>{s.ended_at ? formatIST(s.ended_at) : S.open}</td>
              <td>{s.end_reason ? CO.ends[s.end_reason] ?? s.end_reason : ''}</td>
              <td>{CO.modes[s.choice_mode] ?? s.choice_mode} — {CO.chosenBy[s.chosen_by] ?? s.chosen_by}; {CO.evidence[s.evidence] ?? s.evidence}</td>
              <td>{s.recollections}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
      <div className="table-wrap"><table>
        <caption>{S.eventsTitle}</caption>
        <thead><tr>{Object.values(S.eCols).map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
        <tbody>
          {events.map((e) => (
            <tr key={e.seq}>
              <td>{e.seq}</td><td>{formatIST(e.at)}</td><td>{CO.events[e.kind] ?? e.kind}</td>
              <td>{e.from_status ? CO.statusFromTo(STATUS_TEXT[e.from_status].label, STATUS_TEXT[e.to_status].label)
                : STATUS_TEXT[e.to_status].label}</td>
              <td>{e.reason ? CO.reasons[e.reason] ?? e.reason : ''}</td>
              <td>{CO.doors[e.door] ?? e.door}</td><td>{CO.actors[e.actor_type] ?? e.actor_type}</td>
              <td>{e.lab_id ? <MemberLink id={e.lab_id} /> : ''}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
    </>
  );
}

export default function OrderSupport({ title }: { title: string }) {
  const { id = '' } = useParams<{ id: string }>();
  const valid = isUuid(id);
  const read = useApi<Support | null>((signal) => (valid
    ? api<Support>('GET', apiPath`/api/v1/admin/orders/${id}`, { signal }) : Promise.resolve(null)),
  [id], { isEmpty: () => false });
  return (
    <PageFrame title={title}>
      {!valid ? <p role="alert" className="notice tone-warning"><Icon name="alert" /> {S.badId}</p> : (
        <>
          <p><button type="button" onClick={read.reload}>{TEXT.orders.refresh}</button></p>
          <StateView result={read}>{(o) => (o ? <View o={o} /> : null)}</StateView>
        </>
      )}
    </PageFrame>
  );
}
