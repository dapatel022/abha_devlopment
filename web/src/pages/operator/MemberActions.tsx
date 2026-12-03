/**
 * The operator's acts on one member (plan WEB A22b; backend/app/members/router.py and app/joining/router_admin.py):
 * invite and re-send the invitation, stop the invitation link, suspend / lift a suspension, change the contact, send a
 * key-claim link (the key is never shown to the operator), record a clinic's app authorisation, and the clinic's
 * doctors (verify, deactivate, reactivate, unlink, sign-in invitation). Creating writes carry one Idempotency-Key per
 * intent. Step-up codes for these acts are OD-W8 — not built (NB-034).
 */
import { useState, type FormEvent, type ReactNode } from 'react';
import { api } from '../../api/client';
import { apiPath, isUuid } from '../../api/path';
import { formatPaise } from '../../format/money';
import { formatIST } from '../../format/time';
import { CHANNEL_TEXT, EVIDENCE_TEXT, KIND_TEXT, OT, SUSPEND_TEXT, VERIFICATION_TEXT, type Op } from '../../text/operator';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { useIntentKey } from '../../ui/intent';
import { useWrite } from '../../ui/useWrite';

type View = Op['AdminMemberView'];
type Doctor = Op['DoctorOut'];
const A = OT.actions;
const CHANNELS = Object.keys(CHANNEL_TEXT) as Op['Channel'][];
const REASONS = Object.keys(SUSPEND_TEXT) as Op['SuspendRequest']['reason'][];


function Done({ text }: { text: string | null }) {
  return text ? <p role="status" className="notice tone-ok"><Icon name="check" /> {text}</p> : null;
}

function Box({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return <section aria-labelledby={id} className="op-box"><h3 id={id}>{title}</h3>{children}</section>;
}

/** Invite a new member (POST /admin/invites). Used on the Members page. */
export function InviteForm() {
  const [kind, setKind] = useState<Op['MemberKind']>('LAB');
  const [name, setName] = useState('');
  const [channel, setChannel] = useState<Op['Channel']>('SMS');
  const [destination, setDestination] = useState('');
  const [done, setDone] = useState<string | null>(null);
  const intent = useIntentKey();
  const write = useWrite();

  function submit(e: FormEvent) {
    e.preventDefault();
    const body = { kind, legal_name: name.trim(), channel, destination: destination.trim() };
    if (!body.legal_name || !body.destination) return;
    setDone(null);
    void write.run(async () => {
      // A second identical invite after a success is a NEW act (a new key): never replayed silently (Y-3).
      const out = await intent.run(body, (idempotencyKey) => api<Op['InviteIssued']>('POST', '/api/v1/admin/invites',
        { body, idempotencyKey }));
      setDone(A.invited(out.destination_mask, formatIST(out.expires_at)));
      setName('');
      setDestination('');
    });
  }

  return (
    <Box id="invite" title={A.inviteTitle}>
      <form onSubmit={submit} noValidate>
        <Field label={A.kind}>
          {(p) => <select {...p} value={kind} onChange={(e) => setKind(e.target.value as Op['MemberKind'])}>
            {(Object.keys(KIND_TEXT) as Op['MemberKind'][]).map((k) => <option key={k} value={k}>{KIND_TEXT[k]}</option>)}
          </select>}
        </Field>
        <Field label={A.legalName} required>
          {(p) => <input {...p} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />}
        </Field>
        <Field label={A.channel}>
          {(p) => <select {...p} value={channel} onChange={(e) => setChannel(e.target.value as Op['Channel'])}>
            {CHANNELS.map((c) => <option key={c} value={c}>{CHANNEL_TEXT[c]}</option>)}
          </select>}
        </Field>
        <Field label={A.destination} hint={A.destinationHint} required>
          {(p) => <input {...p} value={destination} autoComplete="off" onChange={(e) => setDestination(e.target.value)} />}
        </Field>
        <button type="submit" disabled={write.busy || !name.trim() || !destination.trim()}>{A.sendInvite}</button>
      </form>
      <Done text={done} />
      <ErrorNotice error={write.error} />
    </Box>
  );
}

function Suspension({ view, memberId, reload }: { view: View; memberId: string; reload(): void }) {
  const p = view.profile;
  const [reason, setReason] = useState<Op['SuspendRequest']['reason'] | ''>('');
  const [asking, setAsking] = useState<'suspend' | 'unsuspend' | null>(null);
  const [money, setMoney] = useState<Op['BillingSummaryOut'] | 'reading' | 'failed' | null>(null);
  const write = useWrite();

  function askUnsuspend() {
    write.setError(null);
    setMoney(null);
    setAsking('unsuspend');
    if (p.kind === 'LAB') {
      // What the lab owes is shown before lifting the suspension; the confirmation waits for it (UX-24, API-23).
      setMoney('reading');
      void api<Op['BillingSummaryOut']>('GET', apiPath`/api/v1/admin/billing/labs/${memberId}/summary`)
        .then(setMoney, () => setMoney('failed'));
    }
  }

  function confirm() {
    const path = asking === 'suspend' ? 'suspend' : 'unsuspend';
    void write.run(async () => {
      await api('POST', apiPath`/api/v1/admin/members/${memberId}/${path}`, asking === 'suspend' ? { body: { reason } } : {});
      setAsking(null);
      setReason('');
      reload();
    });
  }

  const already = write.error?.code === 'ALREADY_SUSPENDED';
  const dialogError = already ? A.alreadySuspended : write.error;
  return (
    <Box id="suspend" title={A.suspendTitle}>
      <form onSubmit={(e) => { e.preventDefault(); if (reason) { write.setError(null); setAsking('suspend'); } }}>
        <Field label={A.suspendReason} required>
          {(fp) => <select {...fp} value={reason} onChange={(e) => setReason(e.target.value as Op['SuspendRequest']['reason'])}>
            <option value="">—</option>
            {REASONS.map((r) => <option key={r} value={r}>{SUSPEND_TEXT[r]}</option>)}
          </select>}
        </Field>
        <button type="submit" className="danger" disabled={write.busy || !reason}>{A.suspend}</button>
      </form>
      {p.suspended ? <button type="button" disabled={write.busy} onClick={askUnsuspend}>{A.unsuspend}</button> : null}
      {asking === null ? <ErrorNotice error={write.error} /> : null}
      <ConfirmDialog open={asking !== null} title={asking === 'suspend' ? A.suspendConfirm : A.unsuspendConfirm}
        confirmLabel={A.confirm} danger={asking === 'suspend'} busy={write.busy} onConfirm={confirm}
        onCancel={() => setAsking(null)} error={dialogError} confirmDisabled={asking === 'unsuspend' && money === 'reading'}>
        <p><strong dir="auto">{OT.member.target(p.legal_name, memberId)}</strong></p>
        {asking === 'suspend' ? <><p>{SUSPEND_TEXT[reason as Op['SuspendRequest']['reason']] ?? ''}</p><p>{A.suspendBody}</p></> : null}
        {asking === 'unsuspend' && money === 'reading' ? <p role="status">{A.unsuspendMoneyWait}</p> : null}
        {asking === 'unsuspend' && money === 'failed' ? <p className="notice tone-warning">{A.unsuspendMoneyFailed}</p> : null}
        {asking === 'unsuspend' && money && typeof money === 'object' ? (
          <>
            <p data-testid="unsuspend-money">{A.unsuspendMoney(OT.money.stages[money.billing_stage] ?? money.billing_stage,
              formatPaise(money.balance_paise))}</p>
            <p className="hint">{A.unsuspendMoneyNote}</p>
          </>
        ) : null}
      </ConfirmDialog>
    </Box>
  );
}

function Invitation({ view, memberId, reload }: { view: View; memberId: string; reload(): void }) {
  const [asking, setAsking] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const write = useWrite();
  if (view.profile.channel_confirmed) return null;

  function reissue() {
    setDone(null);
    void write.run(async () => {
      const out = await api<Op['InviteIssued']>('POST', apiPath`/api/v1/admin/members/${memberId}/reissue-invite`);
      setDone(A.reissued(out.destination_mask, formatIST(out.expires_at)));
    });
  }

  function revoke() {
    void write.run(async () => {
      await api('POST', apiPath`/api/v1/admin/members/${memberId}/channel/revoke`);
      setAsking(false);
      setDone(A.done);
      reload();
    });
  }

  return (
    <Box id="invitation" title={OT.member.channel}>
      <button type="button" disabled={write.busy} onClick={reissue}>{A.reissue}</button>{' '}
      <button type="button" disabled={write.busy} onClick={() => { write.setError(null); setAsking(true); }}>{A.revokeChannel}</button>
      <Done text={done} />
      {asking ? null : <ErrorNotice error={write.error} />}
      <ConfirmDialog open={asking} title={A.revokeConfirm} confirmLabel={A.confirm} danger busy={write.busy}
        onConfirm={revoke} onCancel={() => setAsking(false)} error={write.error}>
        <p><strong dir="auto">{OT.member.target(view.profile.legal_name, memberId)}</strong></p>
        <p>{A.revokeBody}</p>
      </ConfirmDialog>
    </Box>
  );
}

function ContactChange({ memberId }: { memberId: string }) {
  const [channel, setChannel] = useState<Op['Channel']>('SMS');
  const [destination, setDestination] = useState('');
  const [done, setDone] = useState<string | null>(null);
  const write = useWrite();

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!destination.trim()) return;
    setDone(null);
    void write.run(async () => {
      const out = await api<Op['InviteIssued']>('POST', apiPath`/api/v1/admin/members/${memberId}/contact-change`,
        { body: { channel, destination: destination.trim() } });
      setDone(A.contactSent(out.destination_mask, formatIST(out.expires_at)));
      setDestination('');
    });
  }

  return (
    <Box id="contact" title={A.contactTitle}>
      <p className="notice tone-warning"><Icon name="alert" /> {A.contactWarn}</p>
      <form onSubmit={submit} noValidate>
        <Field label={A.channel}>
          {(p) => <select {...p} value={channel} onChange={(e) => setChannel(e.target.value as Op['Channel'])}>
            {CHANNELS.map((c) => <option key={c} value={c}>{CHANNEL_TEXT[c]}</option>)}
          </select>}
        </Field>
        <Field label={A.destination} hint={A.destinationHint} required>
          {(p) => <input {...p} value={destination} autoComplete="off" onChange={(e) => setDestination(e.target.value)} />}
        </Field>
        <button type="submit" disabled={write.busy || !destination.trim()}>{A.sendContactChange}</button>
      </form>
      <Done text={done} />
      <ErrorNotice error={write.error} />
    </Box>
  );
}

function KeyClaim({ memberId }: { memberId: string }) {
  const [name, setName] = useState('');
  const [done, setDone] = useState<string | null>(null);
  const intent = useIntentKey();
  const write = useWrite();

  function submit(e: FormEvent) {
    e.preventDefault();
    const body = { name: name.trim() };
    if (!body.name) return;
    setDone(null);
    void write.run(async () => {
      const out = await intent.run(body, (idempotencyKey) => api<Op['KeyClaimIssued']>('POST',
        apiPath`/api/v1/admin/members/${memberId}/api-key-claims`, { body, idempotencyKey }));
      // Only where the link went and until when: the key itself is collected by the member (never shown here).
      setDone(A.keySent(out.destination_mask, formatIST(out.expires_at)));
      setName('');
    });
  }

  return (
    <Box id="key" title={A.keyTitle}>
      <p className="hint">{A.keyHint}</p>
      <form onSubmit={submit} noValidate>
        <Field label={A.keyName} required>
          {(p) => <input {...p} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}
        </Field>
        <button type="submit" disabled={write.busy || !name.trim()}>{A.sendKeyClaim}</button>
      </form>
      <Done text={done} />
      <ErrorNotice error={write.error} />
    </Box>
  );
}

function Authorisation({ clinicId }: { clinicId: string }) {
  const [app, setApp] = useState('');
  const [done, setDone] = useState<string | null>(null);
  const [appError, setAppError] = useState<string | null>(null);
  const intent = useIntentKey();
  const write = useWrite();

  function submit(e: FormEvent) {
    e.preventDefault();
    const body = { clinic_member_id: clinicId, app_member_id: app.trim() };
    if (!body.app_member_id) return;
    // Said here, not as "Request is not valid" (API-21).
    if (!isUuid(body.app_member_id)) { setAppError(A.appIdInvalid); return; }
    setAppError(null);
    setDone(null);
    void write.run(async () => {
      const out = await intent.run(body, (idempotencyKey) => api<Op['AuthorisationOut']>('POST',
        '/api/v1/admin/app-authorisations', { body, idempotencyKey }));
      setDone(A.authRecorded(formatIST(out.granted_at)));
    });
  }

  return (
    <Box id="auth" title={A.authTitle}>
      <form onSubmit={submit} noValidate>
        <Field label={A.authApp} hint={A.idHint} required error={appError}>
          {(p) => <input {...p} value={app} className="mono" onChange={(e) => setApp(e.target.value)} />}
        </Field>
        <button type="submit" disabled={write.busy || !app.trim()}>{A.authRecord}</button>
      </form>
      <Done text={done} />
      <ErrorNotice error={write.error} />
    </Box>
  );
}

type DoctorAct = 'approve' | 'reject' | 'deactivate' | 'reactivate' | 'unlink' | 'login';

function DoctorRow({ d, view, memberId, reload }: { d: Doctor; view: View; memberId: string; reload(): void }) {
  const [act, setAct] = useState<DoctorAct | null>(null);
  const [note, setNote] = useState('');
  const [name, setName] = useState(d.full_name);
  const [phone, setPhone] = useState('');
  const [chosen, setChosen] = useState<string[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const intent = useIntentKey();
  const write = useWrite();
  // Only THIS doctor's evidence: an approval rests on it (backend members/service.py:_evidence_count — web review r1, Y-2).
  const evidence = view.evidence.filter((ev) => ev.doctor_id === d.id);

  const needsNote = act === 'approve' || act === 'reject';

  function open(next: DoctorAct) {
    write.setError(null);
    setProblem(null);
    setChosen([]);
    setAct(next);
  }

  function go() {
    const current = act;
    if (!current) return;
    // A press that cannot work says why, in the dialog (UX-25) — never a silent no-op.
    if (needsNote && note.trim().length < 3) { setProblem(OT.member.noteTooShort); return; }
    if (current === 'approve' && chosen.length === 0) { setProblem(A.doctorEvidenceNeeded); return; }
    if (current === 'login' && (!name.trim() || !phone.trim())) { setProblem(A.loginNeeds); return; }
    setProblem(null);
    setDone(null);
    void write.run(async () => {
      if (current === 'approve' || current === 'reject') {
        await api('POST', apiPath`/api/v1/admin/members/${memberId}/doctors/${d.id}/verification`, { body: {
          decision: current === 'approve' ? 'APPROVE' : 'REJECT', note: note.trim(),
          ...(current === 'approve' ? { evidence_ids: chosen } : {}), profile_version: view.profile_version } });
      } else if (current === 'login') {
        const body = { full_name: name.trim(), phone: phone.trim() };
        const out = await intent.run(body, (idempotencyKey) => api<Op['StaffInviteIssued']>('POST',
          apiPath`/api/v1/admin/members/${memberId}/doctors/${d.id}/login-invites`, { body, idempotencyKey }));
        setDone(A.loginInvited(out.destination_mask, formatIST(out.expires_at)));
      } else {
        await api('POST', apiPath`/api/v1/admin/members/${memberId}/doctors/${d.id}/${current}`);
      }
      setAct(null);
      setNote('');
      if (current !== 'login') setDone(A.done);
      reload();
    });
  }

  const titles: Record<DoctorAct, string> = { approve: A.doctorVerify(d.full_name), reject: A.doctorReject(d.full_name),
    deactivate: A.doctorDeactivate(d.full_name), reactivate: A.doctorReactivate(d.full_name),
    unlink: A.doctorUnlink(d.full_name), login: A.doctorLoginInvite(d.full_name) };
  return (
    <li>
      <span dir="auto">{OT.member.doctorRow(d.full_name, d.council, d.registration_number)}</span>{' '}
      <span className="muted">({VERIFICATION_TEXT[d.verification_status]}; {d.has_login ? OT.member.doctorLogin
        : OT.member.doctorNoLogin}{d.is_active ? '' : `; ${OT.member.doctorInactive}`})</span>
      <div className="row-actions">
        {d.verification_status !== 'APPROVED' ? <button type="button" onClick={() => open('approve')}>{titles.approve}</button> : null}
        {d.verification_status === 'PENDING' ? <button type="button" onClick={() => open('reject')}>{titles.reject}</button> : null}
        {d.is_active ? <button type="button" onClick={() => open('deactivate')}>{titles.deactivate}</button>
          : <button type="button" onClick={() => open('reactivate')}>{titles.reactivate}</button>}
        {d.has_login ? <button type="button" onClick={() => open('unlink')}>{titles.unlink}</button> : null}
        {!d.has_login && d.is_active ? <button type="button" onClick={() => open('login')}>{titles.login}</button> : null}
      </div>
      <Done text={done} />
      {act ? null : <ErrorNotice error={write.error} />}
      <ConfirmDialog open={act !== null} title={act ? titles[act] : ''} confirmLabel={A.confirm} busy={write.busy}
        danger={act === 'deactivate' || act === 'unlink' || act === 'reject'} onConfirm={go} onCancel={() => setAct(null)}
        error={problem ?? write.error}>
        <p><strong dir="auto">{OT.member.target(view.profile.legal_name, memberId)}</strong></p>
        {act === 'unlink' ? <p>{A.doctorUnlinkBody}</p> : null}
        {act === 'approve' ? (
          evidence.length === 0 ? <p className="notice tone-warning"><Icon name="alert" /> {A.doctorEvidenceNone}</p> : (
            <fieldset>
              <legend>{A.doctorEvidence}</legend>
              {evidence.map((ev) => (
                <label key={ev.id} className="block">
                  <input type="checkbox" checked={chosen.includes(ev.id)}
                    onChange={(e) => setChosen((c) => (e.target.checked ? [...c, ev.id] : c.filter((x) => x !== ev.id)))} />{' '}
                  <span dir="auto">{OT.member.evidenceRow(EVIDENCE_TEXT[ev.kind], ev.document_name, ev.added_by_actor_type)}</span>
                </label>
              ))}
            </fieldset>
          )
        ) : null}
        {needsNote ? (
          <Field label={A.doctorNote} required>
            {(p) => <textarea {...p} value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />}
          </Field>
        ) : null}
        {act === 'login' ? (
          <>
            <Field label={A.loginName} required>
              {(p) => <input {...p} value={name} onChange={(e) => setName(e.target.value)} />}
            </Field>
            <Field label={A.loginPhone} required>
              {(p) => <input {...p} value={phone} inputMode="tel" autoComplete="off" onChange={(e) => setPhone(e.target.value)} />}
            </Field>
          </>
        ) : null}
      </ConfirmDialog>
    </li>
  );
}

export function MemberActions({ view, memberId, reload }: { view: View; memberId: string; reload(): void }) {
  const p = view.profile;
  return (
    <section aria-labelledby="actions-title">
      <h2 id="actions-title">{A.title}</h2>
      <Invitation view={view} memberId={memberId} reload={reload} />
      <Suspension view={view} memberId={memberId} reload={reload} />
      <ContactChange memberId={memberId} />
      <KeyClaim memberId={memberId} />
      {p.kind === 'CLINIC' ? <Authorisation clinicId={memberId} /> : null}
      {p.kind === 'CLINIC' ? (
        <Box id="doctors" title={OT.member.doctorsTitle}>
          {view.doctors.length === 0 ? <p>{OT.member.noDoctors}</p> : (
            <ul>{view.doctors.map((d) => <DoctorRow key={d.id} d={d} view={view} memberId={memberId} reload={reload} />)}</ul>
          )}
        </Box>
      ) : null}
    </section>
  );
}

