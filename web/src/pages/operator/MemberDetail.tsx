/**
 * One member, as the operator decides on it (plan WEB A22a; GET /api/v1/admin/members/{id} —
 * backend/app/members/router.py:member_detail; POST …/verification and …/nabl-verification).
 *
 * ★ Every decision sends the `profile_version` the page SHOWED: a member that changed meanwhile answers 409
 *   PROFILE_CHANGED, and the page reads it again and says so — nobody approves details they have not seen.
 * ★ Held changes are shown side by side: the approved value in use now, then the value waiting for review. There is no
 *   "refuse this change" (NB-007): the page says that suspending is the only stop.
 * ★ "Accredited" only from the network's own NABL check (`nabl_verified`), never from a NABL number alone.
 */
import { useState, type FormEvent, type ReactNode } from 'react';
import { Link, useParams } from 'react-router';
import { api } from '../../api/client';
import type { ApiError } from '../../api/errors';
import { formatIST } from '../../format/time';
import { TEXT } from '../../text/en';
import { EVIDENCE_TEXT, FIELD_TEXT, KIND_TEXT, OT, SUSPEND_TEXT, VERIFICATION_TEXT, type Op } from '../../text/operator';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useWrite } from '../../ui/useWrite';

type View = Op['AdminMemberView'];
type Profile = Op['MemberProfileOut'];
const T = OT.member;

function words(code: string): string {
  return FIELD_TEXT[code] ?? code.replace(/_/g, ' ');
}

/** [field, approved value now, value waiting] for every held change of the profile. */
export function heldRows(p: Profile): Array<[string, string | null, string]> {
  const rows: Array<[string, string | null, string]> = [];
  if (p.pending_webhook_url) rows.push(['webhook_url', p.webhook_url ?? null, p.pending_webhook_url]);
  if (p.pending_abdm_client_id) rows.push(['abdm_client_id', p.abdm_client_id ?? null, p.pending_abdm_client_id]);
  const pending = (p.pending_changes ?? {}) as Record<string, unknown>;
  const approved: Record<string, string | null> = { hfr_id: p.hfr_id, nabl_number: p.nabl_number ?? null,
    address_line2: p.address?.line2 ?? null };
  for (const [field, value] of Object.entries(pending)) {
    rows.push([field, approved[field] ?? null, value === null || value === undefined ? '' : String(value)]);
  }
  return rows;
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return <><dt>{label}</dt><dd>{children}</dd></>;
}

function ProfileFacts({ p }: { p: Profile }) {
  const addr = p.address;
  return (
    <dl className="facts">
      <Fact label={T.kind}>{KIND_TEXT[p.kind]}{p.app_kind ? ` — ${p.app_kind}` : ''}</Fact>
      <Fact label={T.status}>{VERIFICATION_TEXT[p.verification_status]}</Fact>
      {p.verified_at ? <Fact label={T.verifiedAt}>{formatIST(p.verified_at)}</Fact> : null}
      <Fact label={T.joined}>{formatIST(p.created_at)}</Fact>
      <Fact label={T.channel}>{p.channel_confirmed ? T.channelConfirmed : T.channelNotConfirmed}</Fact>
      <Fact label={T.contact}>{p.contact ? <span className="mono">{p.contact.phone_mask ?? p.contact.email_mask ?? ''}</span> : T.notGiven}</Fact>
      <Fact label={T.address}>
        {addr ? <span dir="auto">{[addr.line1, addr.line2, addr.city, addr.district, addr.state, addr.pincode]
          .map((v) => v ?? '').join(', ').replace(/(, )+/g, ', ').replace(/^, |, $/g, '')}</span> : T.notGiven}
      </Fact>
      {p.ce_registration ? <Fact label={T.registration}><span className="mono">{p.ce_registration.number}</span> ({p.ce_registration.state})</Fact> : null}
      {p.kind === 'LAB' ? (
        <>
          <Fact label={T.hfr}>{p.hfr_id ? <span className="mono">{p.hfr_id}</span> : T.notGiven}</Fact>
          <Fact label={T.nabl}>
            {p.nabl_number ? <span className="mono">{p.nabl_number}</span> : T.notGiven}
            {p.nabl_number ? (p.nabl_verified
              ? <p className="notice tone-ok"><Icon name="check" /> {T.accredited}</p>
              : <p className="hint">{T.notChecked}</p>) : null}
          </Fact>
          <Fact label={T.accepting}>{p.accepting_orders ? OT.members.yes : OT.members.no}</Fact>
        </>
      ) : null}
      {p.kind === 'APP' ? <Fact label={T.webhook}>{p.webhook_url ? <span className="mono">{p.webhook_url}</span> : T.notGiven}</Fact> : null}
    </dl>
  );
}

function Held({ p }: { p: Profile }) {
  const rows = heldRows(p);
  if (rows.length === 0) return null;
  return (
    <section aria-labelledby="held">
      <h2 id="held">{T.heldTitle}</h2>
      <table>
        <thead><tr><th scope="col">{T.heldField}</th><th scope="col">{T.heldApproved}</th><th scope="col">{T.heldPending}</th></tr></thead>
        <tbody>
          {rows.map(([field, now, next]) => (
            <tr key={field} data-testid={`held-${field}`}>
              <th scope="row">{words(field)}</th>
              <td className="mono">{now ?? T.heldNone}</td>
              <td className="mono">{next || T.heldNone}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="notice tone-info"><Icon name="info" /> {T.noRefuse}</p>
    </section>
  );
}

function decisionMessage(e: ApiError): string | null {
  if (e.code === 'HFR_ID_IN_USE') return T.hfrInUse;
  return null;
}

function Decision({ view, memberId, onChanged }: { view: View; memberId: string; onChanged(changedMeanwhile: boolean): void }) {
  const p = view.profile;
  const [decision, setDecision] = useState<'APPROVE' | 'REJECT' | ''>('');
  const [note, setNote] = useState('');
  const [chosen, setChosen] = useState<string[]>([]);
  const [done, setDone] = useState(false);
  const write = useWrite();
  const pending = p.verification_status === 'PENDING';

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!decision || !note.trim()) return;
    const version = view.profile_version;
    setDone(false);
    void write.run(async () => {
      try {
        await api('POST', `/api/v1/admin/members/${memberId}/verification`, { body: { decision, note: note.trim(),
          evidence_ids: chosen, profile_version: version } });
        setDone(true);
        setNote('');
        setDecision('');
        onChanged(false);
      } catch (err) {
        if ((err as ApiError).code === 'PROFILE_CHANGED') onChanged(true);
        throw err;
      }
    });
  }

  function nabl() {
    const ids = chosen.filter((id) => view.evidence.some((ev) => ev.id === id && ev.kind === 'NABL_CERTIFICATE'));
    void write.run(async () => {
      try {
        await api('POST', `/api/v1/admin/members/${memberId}/nabl-verification`,
          { body: { evidence_ids: ids, profile_version: view.profile_version } });
        onChanged(false);
      } catch (err) {
        if ((err as ApiError).code === 'PROFILE_CHANGED') onChanged(true);
        throw err;
      }
    });
  }

  const special = write.error ? decisionMessage(write.error) : null;
  const hasNablEvidence = chosen.some((id) => view.evidence.some((ev) => ev.id === id && ev.kind === 'NABL_CERTIFICATE'));
  return (
    <>
      <section aria-labelledby="evidence">
        <h2 id="evidence">{T.evidenceTitle}</h2>
        {view.evidence.length === 0 ? <p>{T.evidenceNone}</p> : (
          <fieldset>
            <legend>{T.useEvidence}</legend>
            {view.evidence.map((ev) => (
              <label key={ev.id} className="block">
                <input type="checkbox" checked={chosen.includes(ev.id)}
                  onChange={(e) => setChosen((c) => (e.target.checked ? [...c, ev.id] : c.filter((x) => x !== ev.id)))} />{' '}
                <span dir="auto">{T.evidenceRow(EVIDENCE_TEXT[ev.kind], ev.document_name, ev.added_by_actor_type)}</span>
              </label>
            ))}
          </fieldset>
        )}
      </section>
      <section aria-labelledby="decision">
        <h2 id="decision">{T.decisionTitle}</h2>
        <form onSubmit={submit} noValidate>
          <p className="hint" data-testid="decision-version">{T.decisionVersion(view.profile_version)}</p>
          <fieldset>
            <legend>{T.decisionTitle}</legend>
            <label><input type="radio" name="decision" checked={decision === 'APPROVE'} onChange={() => setDecision('APPROVE')} /> {T.approve}</label>
            {pending ? <label><input type="radio" name="decision" checked={decision === 'REJECT'} onChange={() => setDecision('REJECT')} /> {T.reject}</label> : null}
          </fieldset>
          {!pending ? <p className="hint">{T.rejectOnlyPending}</p> : null}
          <Field label={T.note} hint={T.noteHint} required>
            {(fp) => <textarea {...fp} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />}
          </Field>
          <button type="submit" className="primary" disabled={write.busy || !decision || !note.trim()}>{T.decide}</button>
        </form>
        {done ? <p role="status" className="notice tone-ok">{T.decided}</p> : null}
      </section>
      {p.kind === 'LAB' && p.nabl_number && !p.nabl_verified ? (
        <section aria-labelledby="nabl">
          <h2 id="nabl">{T.nablTitle}</h2>
          <p>{T.nablExplain}</p>
          <button type="button" disabled={write.busy || !hasNablEvidence} onClick={nabl}>{T.nablCheck}</button>
          {!hasNablEvidence ? <p className="hint">{T.nablNeedsEvidence}</p> : null}
        </section>
      ) : null}
      {special ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{special}</p></div>
        : write.error?.code === 'PROFILE_CHANGED' ? null : <ErrorNotice error={write.error} />}
    </>
  );
}

export default function MemberDetail({ title, actions }: {
  title: string; actions?: (view: View, memberId: string, reload: () => void) => ReactNode;
}) {
  const { id = '' } = useParams<{ id: string }>();
  const read = useApi<View>((signal) => api<View>('GET', `/api/v1/admin/members/${id}`, { signal }), [id],
    { isEmpty: () => false });
  const [changed, setChanged] = useState(false);
  const [round, setRound] = useState(0);

  function changedMeanwhile(yes: boolean) {
    setChanged(yes);
    setRound((n) => n + 1);
    read.reload();
  }

  return (
    <PageFrame title={read.data?.profile.legal_name ?? title}>
      <p><Link to="/operator/members">{T.back}</Link></p>
      {changed ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{T.changed}</p></div> : null}
      <StateView result={read} errorText={{ not_found: TEXT.notFound.title }}>
        {(view) => {
          const p = view.profile;
          return (
            <>
              {p.suspended ? (
                <p className="notice tone-warning"><Icon name="alert" /> {T.suspended(
                  SUSPEND_TEXT[p.suspension_reason as keyof typeof SUSPEND_TEXT] ?? p.suspension_reason ?? '')}</p>
              ) : null}
              <ProfileFacts p={p} />
              {p.missing_fields.length > 0 ? <p className="hint">{T.missing} {p.missing_fields.map(words).join(', ')}</p> : null}
              {p.reverification_required || p.reverification_fields.length > 0 ? (
                <section aria-labelledby="reverify" className="notice tone-warning">
                  <h2 id="reverify">{T.reverifyTitle}</h2>
                  <p>{T.reverifyBody}</p>
                  <ul>{p.reverification_fields.map((f) => <li key={f}>{words(f)}</li>)}</ul>
                </section>
              ) : null}
              <Held p={p} />
              <Decision key={`${view.profile_version}-${round}`} view={view} memberId={id} onChanged={changedMeanwhile} />
              {actions?.(view, id, read.reload)}
            </>
          );
        }}
      </StateView>
    </PageFrame>
  );
}
