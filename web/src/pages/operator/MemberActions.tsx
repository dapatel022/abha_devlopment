/**
 * The operator's acts on one member (plan WEB A22b; backend/app/members/router.py and app/joining/router_admin.py):
 * invite and re-send the invitation, stop the invitation link, suspend / lift a suspension, change the contact, send a
 * key-claim link (the key is never shown to the operator), record a clinic's app authorisation, and the clinic's
 * doctors (verify, deactivate, reactivate, unlink, sign-in invitation). Creating writes carry one Idempotency-Key per
 * intent. Step-up codes for these acts are OD-W8 — not built (NB-034).
 */
import { useState, type FormEvent, type ReactNode } from 'react';
import { api } from '../../api/client';
import type { ApiError } from '../../api/errors';
import { apiPath, isUuid } from '../../api/path';
import { groupedMobile, indianMobile } from '../../format/phone';
import { formatPaise } from '../../format/money';
import { formatIST } from '../../format/time';
import { CHANNEL_TEXT, EVIDENCE_TEXT, KIND_TEXT, OT, SUSPEND_TEXT, VERIFICATION_TEXT, type Op } from '../../text/operator';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { Icon } from '../../ui/Icon';
import { answerKnown, useIntentKey } from '../../ui/intent';
import { useWrite } from '../../ui/useWrite';
import { useLostAnswer } from '../../ui/lostAnswer';

type View = Op['AdminMemberView'];
type Doctor = Op['DoctorOut'];
const A = OT.actions;
const CHANNELS = Object.keys(CHANNEL_TEXT) as Op['Channel'][];
const REASONS = Object.keys(SUSPEND_TEXT) as Op['SuspendRequest']['reason'][];


function Done({ text }: { text: string | null }) {
  return text ? <p role="status" className="notice tone-ok"><Icon name="check" /> {text}</p> : null;
}

/** An act whose answer was lost (API2-27): said in words, never as "failed". */
function Unconfirmed({ text }: { text: string | null }) {
  return text ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{text}</p></div> : null;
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
  const lost = useLostAnswer<string>();
  const write = useWrite();

  function submit(e: FormEvent) {
    e.preventDefault();
    const body = { kind, legal_name: name.trim(), channel, destination: destination.trim() };
    if (!body.legal_name || !body.destination) return;
    // A changed invite after a lost answer is held once with a warning (API2-29).
    if (!lost.maySend(body)) return;
    setDone(null);
    void write.run(async () => {
      // A second identical invite after a success is a NEW act (a new key): never replayed silently (Y-3).
      let out: Op['InviteIssued'];
      try {
        out = await intent.run(body, (idempotencyKey) => api<Op['InviteIssued']>('POST', '/api/v1/admin/invites',
          { body, idempotencyKey }));
      } catch (err) { lost.settle(body, body.legal_name, err); throw err; }
      lost.settle(body, body.legal_name);
      setDone(A.invited(out.destination_mask, formatIST(out.expires_at)));
      setName('');
      setDestination('');
    });
  }

  return (
    <Box id="invite" title={A.inviteTitle}>
      <form onSubmit={submit} noValidate onKeyDown={noImplicitSubmit}>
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
      <Unconfirmed text={lost.warning !== null ? A.inviteLost(lost.warning) : null} />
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
  const [unconfirmed, setUnconfirmed] = useState<string | null>(null);
  const write = useWrite();

  function askUnsuspend() {
    write.setError(null);
    setUnconfirmed(null);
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
    setUnconfirmed(null);
    void write.run(async () => {
      try {
        await api('POST', apiPath`/api/v1/admin/members/${memberId}/${path}`, asking === 'suspend' ? { body: { reason } } : {});
      } catch (err) {
        if (answerKnown(err)) throw err;
        // The answer was lost: it may have happened. Say so and read the member again (API2-27).
        setAsking(null);
        setUnconfirmed(path === 'suspend' ? A.lostSuspend : A.lostUnsuspend);
        reload();
        return;
      }
      setAsking(null);
      setReason('');
      reload();
    });
  }

  const already = write.error?.code === 'ALREADY_SUSPENDED';
  const dialogError = already ? A.alreadySuspended : write.error;
  return (
    <Box id="suspend" title={A.suspendTitle}>
      <form onSubmit={(e) => { e.preventDefault(); if (reason) { write.setError(null); setUnconfirmed(null); setAsking('suspend'); } }}
        onKeyDown={noImplicitSubmit}>
        <Field label={A.suspendReason} required>
          {(fp) => <select {...fp} value={reason} onChange={(e) => setReason(e.target.value as Op['SuspendRequest']['reason'])}>
            <option value="">—</option>
            {REASONS.map((r) => <option key={r} value={r}>{SUSPEND_TEXT[r]}</option>)}
          </select>}
        </Field>
        <button type="submit" className="danger" disabled={write.busy || !reason}>{A.suspend}</button>
      </form>
      {p.suspended ? <button type="button" disabled={write.busy} onClick={askUnsuspend}>{A.unsuspend}</button> : null}
      <Unconfirmed text={unconfirmed} />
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
  const [asking, setAsking] = useState<'reissue' | 'revoke' | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [unconfirmed, setUnconfirmed] = useState<string | null>(null);
  const write = useWrite();
  if (view.profile.channel_confirmed) return null;

  function open(which: 'reissue' | 'revoke') { write.setError(null); setUnconfirmed(null); setAsking(which); }

  function reissue() {
    setDone(null);
    void write.run(async () => {
      let out: Op['InviteIssued'];
      try {
        out = await api<Op['InviteIssued']>('POST', apiPath`/api/v1/admin/members/${memberId}/reissue-invite`);
      } catch (err) {
        if (answerKnown(err)) throw err;
        setAsking(null);
        setUnconfirmed(A.lostReissue);
        return;
      }
      setAsking(null);
      setDone(A.reissued(out.destination_mask, formatIST(out.expires_at)));
    });
  }

  function revoke() {
    void write.run(async () => {
      await api('POST', apiPath`/api/v1/admin/members/${memberId}/channel/revoke`);
      setAsking(null);
      setDone(A.done);
      reload();
    });
  }

  return (
    <Box id="invitation" title={OT.member.channel}>
      <button type="button" disabled={write.busy} onClick={() => open('reissue')}>{A.reissue}</button>{' '}
      <button type="button" disabled={write.busy} onClick={() => open('revoke')}>{A.revokeChannel}</button>
      <Done text={done} />
      <Unconfirmed text={unconfirmed} />
      {asking ? null : <ErrorNotice error={write.error} />}
      <ConfirmDialog open={asking !== null} title={asking === 'reissue' ? A.reissueConfirmTitle : A.revokeConfirm}
        confirmLabel={A.confirm} danger={asking === 'revoke'} busy={write.busy}
        onConfirm={asking === 'reissue' ? reissue : revoke} onCancel={() => setAsking(null)} error={write.error}>
        <p><strong dir="auto">{OT.member.target(view.profile.legal_name, memberId)}</strong></p>
        <p>{asking === 'reissue' ? A.reissueConfirmBody : A.revokeBody}</p>
      </ConfirmDialog>
    </Box>
  );
}

/** A destination read back so a wrong digit is seen: a mobile in groups (+91 98765 00002), an email as typed. */
function readBack(channel: Op['Channel'], typed: string): string {
  const mobile = channel === 'EMAIL' ? null : indianMobile(typed);
  return mobile ? groupedMobile(mobile) : typed.trim();
}

/** The same contact typed twice: mobiles compared by their digits, emails without case. */
function sameContact(channel: Op['Channel'], a: string, b: string): boolean {
  if (channel !== 'EMAIL') {
    const x = indianMobile(a);
    const y = indianMobile(b);
    if (x && y) return x === y;
  }
  return a.trim().toLowerCase() === b.trim().toLowerCase();
}

function ContactChange({ memberId, name }: { memberId: string; name: string }) {
  const [channel, setChannel] = useState<Op['Channel']>('SMS');
  const [destination, setDestination] = useState('');
  const [again, setAgain] = useState('');
  const [mismatch, setMismatch] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [unconfirmed, setUnconfirmed] = useState<string | null>(null);
  const write = useWrite();

  /** Typed twice, then read back in a confirmation naming the member (SEC2-4): nothing is sent before "Yes". */
  function submit(e: FormEvent) {
    e.preventDefault();
    if (!destination.trim()) return;
    if (!sameContact(channel, destination, again)) { setMismatch(A.contactMismatch); return; }
    setMismatch(null);
    setUnconfirmed(null);
    write.setError(null);
    setAsking(true);
  }

  function send() {
    setDone(null);
    void write.run(async () => {
      let out: Op['InviteIssued'];
      try {
        out = await api<Op['InviteIssued']>('POST', apiPath`/api/v1/admin/members/${memberId}/contact-change`,
          { body: { channel, destination: destination.trim() } });
      } catch (err) {
        if (answerKnown(err)) throw err;
        setAsking(false);
        setUnconfirmed(A.lostContact);
        return;
      }
      setAsking(false);
      setDone(A.contactSent(out.destination_mask, formatIST(out.expires_at)));
      setDestination('');
      setAgain('');
    });
  }

  return (
    <Box id="contact" title={A.contactTitle}>
      <p className="notice tone-warning"><Icon name="alert" /> {A.contactWarn}</p>
      <form onSubmit={submit} noValidate onKeyDown={noImplicitSubmit}>
        <Field label={A.channel}>
          {(p) => <select {...p} value={channel} onChange={(e) => setChannel(e.target.value as Op['Channel'])}>
            {CHANNELS.map((c) => <option key={c} value={c}>{CHANNEL_TEXT[c]}</option>)}
          </select>}
        </Field>
        <Field label={A.destination} hint={A.destinationHint} required>
          {(p) => <input {...p} value={destination} autoComplete="off" onChange={(e) => setDestination(e.target.value)} />}
        </Field>
        <Field label={A.contactAgain} required error={mismatch}>
          {(p) => <input {...p} value={again} autoComplete="off" onChange={(e) => setAgain(e.target.value)} />}
        </Field>
        <button type="submit" disabled={write.busy || !destination.trim()}>{A.sendContactChange}</button>
      </form>
      <Done text={done} />
      <Unconfirmed text={unconfirmed} />
      {asking ? null : <ErrorNotice error={write.error} />}
      <ConfirmDialog open={asking} title={A.contactConfirmTitle} confirmLabel={A.confirm} danger busy={write.busy}
        onConfirm={send} onCancel={() => setAsking(false)} error={write.error}>
        <p><strong dir="auto">{OT.member.target(name, memberId)}</strong></p>
        <p><strong className="mono">{readBack(channel, destination)}</strong></p>
        <p>{A.contactConfirmBody(readBack(channel, destination), CHANNEL_TEXT[channel])}</p>
      </ConfirmDialog>
    </Box>
  );
}

function KeyClaim({ memberId, member }: { memberId: string; member: string }) {
  const [name, setName] = useState('');
  const [asking, setAsking] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const intent = useIntentKey();
  const write = useWrite();

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    write.setError(null);
    setAsking(true);
  }

  function send() {
    const body = { name: name.trim() };
    setDone(null);
    void write.run(async () => {
      const out = await intent.run(body, (idempotencyKey) => api<Op['KeyClaimIssued']>('POST',
        apiPath`/api/v1/admin/members/${memberId}/api-key-claims`, { body, idempotencyKey }));
      setAsking(false);
      // Only where the link went and until when: the key itself is collected by the member (never shown here).
      setDone(A.keySent(out.destination_mask, formatIST(out.expires_at)));
      setName('');
    });
  }

  return (
    <Box id="key" title={A.keyTitle}>
      <p className="hint">{A.keyHint}</p>
      <form onSubmit={submit} noValidate onKeyDown={noImplicitSubmit}>
        <Field label={A.keyName} required>
          {(p) => <input {...p} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}
        </Field>
        <button type="submit" disabled={write.busy || !name.trim()}>{A.sendKeyClaim}</button>
      </form>
      <Done text={done} />
      {asking ? null : <ErrorNotice error={write.error} />}
      <ConfirmDialog open={asking} title={A.keyConfirmTitle} confirmLabel={A.confirm} busy={write.busy}
        onConfirm={send} onCancel={() => setAsking(false)} error={write.error}>
        <p><strong dir="auto">{OT.member.target(member, memberId)}</strong></p>
        <p>{A.keyConfirmBody(name.trim())}</p>
      </ConfirmDialog>
    </Box>
  );
}

type AppRead = { state: 'reading' } | { state: 'read'; view: View } | { state: 'failed'; error: ApiError | null };

function Authorisation({ clinicId, clinicName }: { clinicId: string; clinicName: string }) {
  const [app, setApp] = useState('');
  const [done, setDone] = useState<string | null>(null);
  const [appError, setAppError] = useState<string | null>(null);
  const [asking, setAsking] = useState<{ id: string; read: AppRead } | null>(null);
  const intent = useIntentKey();
  const write = useWrite();

  /** SEC2-4: the typed app is READ first and named with the clinic before anything is recorded. */
  function submit(e: FormEvent) {
    e.preventDefault();
    const id = app.trim();
    if (!id) return;
    // Said here, not as "Request is not valid" (API-21).
    if (!isUuid(id)) { setAppError(A.appIdInvalid); return; }
    setAppError(null);
    write.setError(null);
    setAsking({ id, read: { state: 'reading' } });
    api<View>('GET', apiPath`/api/v1/admin/members/${id}`).then(
      (view) => setAsking((a) => (a && a.id === id ? { id, read: { state: 'read', view } } : a)),
      (err: unknown) => setAsking((a) => (a && a.id === id
        ? { id, read: { state: 'failed', error: (err as ApiError) ?? null } } : a)));
  }

  const read = asking?.read;
  const appView = read?.state === 'read' ? read.view : null;
  const isApp = appView?.profile.kind === 'APP';

  function record() {
    if (!asking || !isApp) return;
    const body = { clinic_member_id: clinicId, app_member_id: asking.id };
    setDone(null);
    void write.run(async () => {
      const out = await intent.run(body, (idempotencyKey) => api<Op['AuthorisationOut']>('POST',
        '/api/v1/admin/app-authorisations', { body, idempotencyKey }));
      setAsking(null);
      setDone(A.authRecorded(formatIST(out.granted_at)));
    });
  }

  return (
    <Box id="auth" title={A.authTitle}>
      <form onSubmit={submit} noValidate onKeyDown={noImplicitSubmit}>
        <Field label={A.authApp} hint={A.idHint} required error={appError}>
          {(p) => <input {...p} value={app} className="mono" onChange={(e) => setApp(e.target.value)} />}
        </Field>
        <button type="submit" disabled={write.busy || !app.trim()}>{A.authRecord}</button>
      </form>
      <Done text={done} />
      {asking ? null : <ErrorNotice error={write.error} />}
      <ConfirmDialog open={asking !== null} title={A.authConfirmTitle} confirmLabel={A.authConfirm} busy={write.busy}
        onConfirm={record} onCancel={() => setAsking(null)} error={write.error} confirmDisabled={!isApp}>
        <p><strong dir="auto">{A.authConfirmClinic(OT.member.target(clinicName, clinicId))}</strong></p>
        {read?.state === 'reading' ? <p role="status">{A.authReading}</p> : null}
        {read?.state === 'failed' ? <p className="notice tone-warning"><Icon name="alert" /> {A.authReadFailed}</p> : null}
        {appView ? (isApp ? (
          <p><strong dir="auto">{A.authConfirmApp(appView.profile.legal_name,
            `${KIND_TEXT.APP}${appView.profile.app_kind ? ` — ${appView.profile.app_kind}` : ''}`)}</strong>
            {' '}<span className="mono">{asking?.id}</span></p>
        ) : (
          <p className="notice tone-warning"><Icon name="alert" /> <span dir="auto">{appView.profile.legal_name}</span>:{' '}
            {A.authNotApp(KIND_TEXT[appView.profile.kind])}</p>
        )) : null}
        {isApp ? <p>{A.authEffect}</p> : null}
      </ConfirmDialog>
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
  const [changed, setChanged] = useState(false);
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
    setChanged(false);
    void write.run(async () => {
      if (current === 'approve' || current === 'reject') {
        try {
          await api('POST', apiPath`/api/v1/admin/members/${memberId}/doctors/${d.id}/verification`, { body: {
            decision: current === 'approve' ? 'APPROVE' : 'REJECT', note: note.trim(),
            ...(current === 'approve' ? { evidence_ids: chosen } : {}), profile_version: view.profile_version } });
        } catch (err) {
          // API2-23: the member changed meanwhile (or a timed-out approval already landed): close, read again, say why.
          if ((err as ApiError).code !== 'PROFILE_CHANGED') throw err;
          setAct(null);
          setChanged(true);
          reload();
          return;
        }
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
      <Unconfirmed text={changed ? OT.member.changed : null} />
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
      <ContactChange memberId={memberId} name={p.legal_name} />
      <KeyClaim memberId={memberId} member={p.legal_name} />
      {p.kind === 'CLINIC' ? <Authorisation clinicId={memberId} clinicName={p.legal_name} /> : null}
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

