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
import { apiPath, isUuid } from '../../api/path';
import type { ApiError } from '../../api/errors';
import { formatIST } from '../../format/time';
import { TEXT } from '../../text/en';
import { EVIDENCE_TEXT, FIELD_TEXT, KIND_TEXT, OT, SUSPEND_TEXT, VERIFICATION_TEXT, type Op } from '../../text/operator';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { useIntentKey } from '../../ui/intent';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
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
      <div className="table-wrap"><table>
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
      </table></div>
      <p className="notice tone-info"><Icon name="info" /> {T.noRefuse}</p>
    </section>
  );
}

function decisionMessage(e: ApiError): string | null {
  if (e.code === 'HFR_ID_IN_USE') return T.hfrInUse;
  return null;
}

/** Member evidence (not about one doctor): the only rows a MEMBER decision may rest on (web review r1, Y-2). */
function memberEvidence(view: View): View['evidence'] {
  return view.evidence.filter((ev) => ev.doctor_id === null);
}

function Decision({ view, memberId, onChanged, onDecided }: {
  view: View; memberId: string; onChanged(changedMeanwhile: boolean): void; onDecided(): void;
}) {
  const p = view.profile;
  const [decision, setDecision] = useState<'APPROVE' | 'REJECT' | ''>('');
  const [note, setNote] = useState('');
  const [noteError, setNoteError] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [asking, setAsking] = useState<'decision' | 'nabl' | null>(null);
  const write = useWrite();
  const pending = p.verification_status === 'PENDING';
  const evidence = memberEvidence(view);
  const target = T.target(p.legal_name, memberId);

  /** "Record the decision" asks first, naming the member and the decision (UX-11). */
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!decision) return;
    if (note.trim().length < 3) { setNoteError(T.noteTooShort); return; }
    setNoteError(null);
    write.setError(null);
    setAsking('decision');
  }

  function confirmDecision() {
    const version = view.profile_version;
    void write.run(async () => {
      try {
        await api('POST', apiPath`/api/v1/admin/members/${memberId}/verification`, { body: { decision, note: note.trim(),
          evidence_ids: chosen, profile_version: version } });
        setAsking(null);
        setNote('');
        setDecision('');
        onDecided();
        onChanged(false);
      } catch (err) {
        if ((err as ApiError).code === 'PROFILE_CHANGED') { setAsking(null); onChanged(true); }
        throw err;
      }
    });
  }

  function confirmNabl() {
    const ids = chosen.filter((id) => evidence.some((ev) => ev.id === id && ev.kind === 'NABL_CERTIFICATE'));
    void write.run(async () => {
      try {
        await api('POST', apiPath`/api/v1/admin/members/${memberId}/nabl-verification`,
          { body: { evidence_ids: ids, profile_version: view.profile_version } });
        setAsking(null);
        onDecided();
        onChanged(false);
      } catch (err) {
        if ((err as ApiError).code === 'PROFILE_CHANGED') { setAsking(null); onChanged(true); }
        throw err;
      }
    });
  }

  const special = write.error ? decisionMessage(write.error) : null;
  const shownError = special ?? (write.error?.code === 'PROFILE_CHANGED' ? null : write.error);
  const hasNablEvidence = chosen.some((id) => evidence.some((ev) => ev.id === id && ev.kind === 'NABL_CERTIFICATE'));
  return (
    <>
      <section aria-labelledby="evidence">
        <h2 id="evidence">{T.evidenceTitle}</h2>
        {evidence.length === 0 ? <p>{T.evidenceNone}</p> : (
          <fieldset>
            <legend>{T.useEvidence}</legend>
            {evidence.map((ev) => (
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
        <form onSubmit={submit} noValidate onKeyDown={noImplicitSubmit}>
          <p className="hint" data-testid="decision-version">{T.decisionVersion(view.profile_version)}</p>
          <fieldset>
            <legend>{T.decisionTitle}</legend>
            <label><input type="radio" name="decision" checked={decision === 'APPROVE'} onChange={() => setDecision('APPROVE')} /> {T.approve}</label>
            {pending ? <label><input type="radio" name="decision" checked={decision === 'REJECT'} onChange={() => setDecision('REJECT')} /> {T.reject}</label> : null}
          </fieldset>
          {!pending ? <p className="hint">{T.rejectOnlyPending}</p> : null}
          <Field label={T.note} hint={T.noteHint} required error={noteError}>
            {(fp) => <textarea {...fp} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />}
          </Field>
          <button type="submit" className="primary" disabled={write.busy || !decision || !note.trim()}>{T.decide}</button>
        </form>
      </section>
      {p.kind === 'LAB' && p.nabl_number && !p.nabl_verified ? (
        <section aria-labelledby="nabl">
          <h2 id="nabl">{T.nablTitle}</h2>
          <p>{T.nablExplain}</p>
          <button type="button" disabled={write.busy || !hasNablEvidence}
            onClick={() => { write.setError(null); setAsking('nabl'); }}>{T.nablCheck}</button>
          {!hasNablEvidence ? <p className="hint">{T.nablNeedsEvidence}</p> : null}
        </section>
      ) : null}
      {asking === null && shownError ? (typeof shownError === 'string'
        ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{shownError}</p></div>
        : <ErrorNotice error={shownError} />) : null}
      <ConfirmDialog open={asking === 'decision'} busy={write.busy} danger={decision === 'REJECT'}
        title={T.decisionConfirmTitle(decision === 'REJECT' ? T.reject : T.approve)} confirmLabel={T.decisionConfirm}
        onConfirm={confirmDecision} onCancel={() => setAsking(null)} error={shownError}>
        <p><strong dir="auto">{target}</strong></p>
        <p>{T.note}: <span dir="auto">{note.trim()}</span></p>
        <p>{T.decisionConfirmBody}</p>
      </ConfirmDialog>
      <ConfirmDialog open={asking === 'nabl'} busy={write.busy} title={T.nablConfirmTitle} confirmLabel={T.decisionConfirm}
        onConfirm={confirmNabl} onCancel={() => setAsking(null)} error={shownError}>
        <p><strong dir="auto">{target}</strong></p>
        <p>{T.nablConfirmBody}</p>
      </ConfirmDialog>
    </>
  );
}

const CONTENT_TYPES = new Set(['application/pdf', 'image/jpeg', 'image/png']);
const DOCTOR_KINDS = new Set<Op['EvidenceKind']>(['MEDICAL_COUNCIL_REGISTRATION', 'HPR_LOOKUP']);
const EVIDENCE_KINDS = Object.keys(EVIDENCE_TEXT) as Op['EvidenceKind'][];

async function sha256Hex(file: File): Promise<string | null> {
  try {
    if (!globalThis.crypto?.subtle) return null;
    const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
    return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
  } catch {
    return null;
  }
}

/**
 * The operator records evidence it gathered itself — a registry look-up (HPR, HFR) or a document it checked
 * (POST /admin/members/{id}/evidence, one Idempotency-Key per intent; web review r1, Y-2). The file stays with the
 * operator: only its name, type, size and SHA-256 are recorded. The member is read again (its version moved).
 */
function EvidenceForm({ view, memberId, onAdded }: { view: View; memberId: string; onAdded(): void }) {
  const [kind, setKind] = useState<Op['EvidenceKind']>('HPR_LOOKUP');
  const [doctorId, setDoctorId] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState('');
  const [errors, setErrors] = useState<{ file?: string; doctor?: string; name?: string }>({});
  const [done, setDone] = useState(false);
  const intent = useIntentKey();
  const write = useWrite();
  const forDoctor = DOCTOR_KINDS.has(kind);

  function submit(e: FormEvent) {
    e.preventDefault();
    const found: typeof errors = {};
    if (!file || !CONTENT_TYPES.has(file.type) || file.size < 1 || file.size > 20_000_000) found.file = T.evidenceNeedsFile;
    if (forDoctor && !doctorId) found.doctor = T.evidenceNeedsDoctor;
    if (!name.trim()) found.name = T.evidenceNeedsName;
    setErrors(found);
    if (Object.keys(found).length > 0 || !file) return;
    const chosen = file;
    setDone(false);
    void write.run(async () => {
      const sha256 = await sha256Hex(chosen);
      const body = { kind, document_name: name.trim(), content_type: chosen.type, size_bytes: chosen.size,
        // A chosen doctor is kept for EVERY kind (API2-24): "Other" evidence of Dr X is Dr X's, not the member's.
        ...(doctorId ? { doctor_id: doctorId } : {}), ...(sha256 ? { sha256 } : {}) };
      await intent.run(body, (idempotencyKey) => api('POST', apiPath`/api/v1/admin/members/${memberId}/evidence`,
        { body, idempotencyKey }));
      setFile(null);
      setName('');
      setDone(true);
      onAdded();
    });
  }

  return (
    <section aria-labelledby="evidence-add">
      <h2 id="evidence-add">{T.evidenceAddTitle}</h2>
      <p className="hint">{T.evidenceAddHint}</p>
      <form onSubmit={submit} noValidate onKeyDown={noImplicitSubmit}>
        <Field label={T.evidenceKind}>
          {(fp) => <select {...fp} value={kind} onChange={(e) => setKind(e.target.value as Op['EvidenceKind'])}>
            {EVIDENCE_KINDS.map((k) => <option key={k} value={k}>{EVIDENCE_TEXT[k]}</option>)}
          </select>}
        </Field>
        <Field label={T.evidenceDoctor} hint={T.evidenceDoctorHint} required={forDoctor} error={errors.doctor}>
          {(fp) => <select {...fp} value={doctorId} onChange={(e) => setDoctorId(e.target.value)}>
            <option value="">{T.evidenceNoDoctor}</option>
            {view.doctors.map((d) => <option key={d.id} value={d.id}>{d.full_name}</option>)}
          </select>}
        </Field>
        <Field label={T.evidenceFile} required error={errors.file}>
          {(fp) => <input {...fp} type="file" accept="application/pdf,image/jpeg,image/png"
            onChange={(e) => { const f = e.target.files?.[0] ?? null; setFile(f); if (f && !name) setName(f.name); }} />}
        </Field>
        <Field label={T.evidenceName} required error={errors.name}>
          {(fp) => <input {...fp} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />}
        </Field>
        <button type="submit" disabled={write.busy}>{T.evidenceAdd}</button>
      </form>
      {done ? <p role="status" className="notice tone-ok"><Icon name="check" /> {T.evidenceAdded}</p> : null}
      <ErrorNotice error={write.error} />
    </section>
  );
}

export default function MemberDetail({ title, actions }: {
  title: string; actions?: (view: View, memberId: string, reload: () => void) => ReactNode;
}) {
  const { id = '' } = useParams<{ id: string }>();
  // A typed address that is not a member id is never sent anywhere (web review r1, Y-13).
  const valid = isUuid(id);
  const read = useApi<View | null>((signal) => (valid
    ? api<View>('GET', apiPath`/api/v1/admin/members/${id}`, { signal }) : Promise.resolve(null)), [id],
  { isEmpty: (d) => d === null });
  const [changed, setChanged] = useState(false);
  const [round, setRound] = useState(0);
  // Said after the re-read that follows a decision (it remounts the form — API-16).
  const [decided, setDecided] = useState(false);

  function changedMeanwhile(yes: boolean) {
    setChanged(yes);
    if (yes) setDecided(false);
    setRound((n) => n + 1);
    read.reload();
  }

  return (
    <PageFrame title={read.data?.profile.legal_name ?? title}>
      <p><Link to="/operator/members">{T.back}</Link></p>
      {changed ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{T.changed}</p></div> : null}
      {decided ? <p role="status" className="notice tone-ok"><Icon name="check" /> {T.decided}</p> : null}
      <StateView result={read} errorText={{ not_found: TEXT.notFound.title }} empty={<p>{TEXT.notFound.title}</p>}>
        {(view) => {
          if (!view) return null;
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
              <Decision key={`${view.profile_version}-${round}`} view={view} memberId={id} onChanged={changedMeanwhile}
                onDecided={() => setDecided(true)} />
              <EvidenceForm view={view} memberId={id} onAdded={() => { setDecided(false); read.reload(); }} />
              {actions?.(view, id, read.reload)}
            </>
          );
        }}
      </StateView>
    </PageFrame>
  );
}
