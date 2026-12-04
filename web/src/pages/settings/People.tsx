/**
 * The member's people (plan WEB A9): who has access (masks only) with "remove access", the invites not yet accepted
 * with "withdraw", and a staff invite whose roles follow the member's kind (backend/app/joining/service.py:
 * ROLES_BY_KIND); a DOCTOR login names one doctor record without a login. Step-up OTP for admin-role invites is
 * owner decision OD-W7 — not built.
 */
import { useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { asRole, type Role } from '../../auth/roles';
import { useSession } from '../../auth/SessionProvider';
import { indianMobile } from '../../format/phone';
import { TEXT } from '../../text/en';
import { ROLE_TEXT } from '../../text/roles';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { IndiaTime } from '../../ui/IndiaTime';
import { PageFrame } from '../../ui/PageFrame';
import { PersonName } from '../../ui/PersonName';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useIntentKey } from '../../ui/intent';
import { useWrite } from '../../ui/useWrite';

type Person = Schemas['MemberPersonOut'];
type Invite = Schemas['PendingStaffInvite'];
type DoctorOut = Schemas['DoctorOut'];
const T = TEXT.settings;
const ROLES_BY_KIND: Record<string, Role[]> = {
  CLINIC: ['DOCTOR', 'CLINIC_STAFF', 'CLINIC_ADMIN'],
  LAB: ['LAB_STAFF', 'LAB_ADMIN'],
};

function roleWords(role: string): string {
  const r = asRole(role);
  return r ? ROLE_TEXT[r] : role;
}

function InviteForm({ kind, onSent }: { kind: string; onSent(): void }) {
  const roles = ROLES_BY_KIND[kind] ?? [];
  const [role, setRole] = useState<Role | ''>('');
  const [doctorId, setDoctorId] = useState('');
  const [fullName, setFullName] = useState('');
  const [phone, setPhone] = useState('');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [sent, setSent] = useState<string | null>(null);
  const intent = useIntentKey();
  const write = useWrite();
  const doctors = useApi<Schemas['DoctorList']>((signal) => (role === 'DOCTOR'
    ? api<Schemas['DoctorList']>('GET', '/api/v1/members/me/doctors', { signal })
    : Promise.resolve({ items: [] })), [role], { isEmpty: () => false });
  const free: DoctorOut[] = (doctors.data?.items ?? []).filter((d) => !d.has_login && d.is_active);

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const found: Record<string, string> = {};
    if (!role) found.role = T.errors.role;
    if (role === 'DOCTOR' && !doctorId) found.doctor = T.errors.doctor;
    if (fullName.trim().length < 2) found.fullName = T.errors.fullName;
    const mobile = indianMobile(phone);
    if (!mobile) found.mobile = T.errors.mobile;
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    const body = { role, full_name: fullName.trim(), phone: mobile, ...(role === 'DOCTOR' ? { doctor_id: doctorId } : {}) };
    setSent(null);
    void write.run(async () => {
      const answer = await intent.run(body, (idempotencyKey) => api<Schemas['StaffInviteIssued']>('POST',
        '/api/v1/members/me/staff-invites', { body, idempotencyKey }));
      setSent(answer.destination_mask);
      setRole(''); setDoctorId(''); setFullName(''); setPhone('');
      onSent();
    });
  }

  return (
    <form noValidate onKeyDown={noImplicitSubmit} onSubmit={onSubmit}>
      <h2>{T.inviteTitle}</h2>
      <Field label={T.role} required error={errors.role}>
        {(p) => (
          <select {...p} value={role} onChange={(e) => { setRole(asRole(e.target.value) ?? ''); setDoctorId(''); }}>
            <option value="">{TEXT.join.choose}</option>
            {roles.map((r) => <option key={r} value={r}>{ROLE_TEXT[r]}</option>)}
          </select>
        )}
      </Field>
      {role === 'DOCTOR' ? (
        <StateView result={doctors}>
          {() => (free.length === 0 ? <p className="notice tone-info">{T.noDoctorFree}</p> : (
            <Field label={T.whichDoctor} hint={T.whichDoctorHint} required error={errors.doctor}>
              {(p) => (
                <select {...p} value={doctorId} onChange={(e) => setDoctorId(e.target.value)}>
                  <option value="">{TEXT.join.choose}</option>
                  {free.map((d) => <option key={d.id} value={d.id}>{d.full_name}</option>)}
                </select>
              )}
            </Field>
          ))}
        </StateView>
      ) : null}
      <Field label={T.fullName} required error={errors.fullName}>
        {(p) => <input {...p} value={fullName} onChange={(e) => setFullName(e.target.value)} />}
      </Field>
      <Field label={T.mobile} hint={T.mobileHint} required error={errors.mobile}>
        {(p) => <input {...p} type="tel" inputMode="tel" value={phone} onChange={(e) => setPhone(e.target.value)} />}
      </Field>
      <ErrorNotice error={write.error} />
      <div aria-live="polite">{sent ? <p className="notice tone-ok">{T.inviteSent(sent)}</p> : null}</div>
      <button type="submit" className="primary" disabled={write.busy}>{T.sendInvite}</button>
    </form>
  );
}

export default function People({ title }: { title: string }) {
  const { me, membership } = useSession();
  const people = useApi<Schemas['MemberPeople']>((signal) => api('GET', '/api/v1/members/me/memberships', { signal }), []);
  const invites = useApi<Schemas['PendingStaffInvites']>((signal) => api('GET', '/api/v1/members/me/staff-invites',
    { signal }), []);
  const [removing, setRemoving] = useState<Person | null>(null);
  const [withdrawing, setWithdrawing] = useState<Invite | null>(null);
  const write = useWrite();

  function confirmRemove() {
    const person = removing;
    if (!person) return;
    void write.run(async () => {
      await api('POST', apiPath`/api/v1/members/me/memberships/${person.id}/revoke`);
      setRemoving(null);
      people.reload();
    });
  }

  function confirmWithdraw() {
    const invite = withdrawing;
    if (!invite) return;
    void write.run(async () => {
      await api('POST', apiPath`/api/v1/members/me/staff-invites/${invite.id}/revoke`);
      setWithdrawing(null);
      invites.reload();
    });
  }

  return (
    <PageFrame title={title}>
      <StateView result={people}>
        {(data) => (
          <div className="table-wrap"><table>
            <caption className="sr-only">{T.peopleTitle}</caption>
            <thead>
              <tr>
                <th scope="col">{T.peopleColumns.name}</th><th scope="col">{T.peopleColumns.role}</th>
                <th scope="col">{T.peopleColumns.phone}</th><th scope="col">{T.peopleColumns.since}</th>
                <th scope="col"><span className="sr-only">{T.removeConfirm}</span></th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((p) => (
                <tr key={p.id}>
                  <td><PersonName name={p.full_name} /></td>
                  <td>{roleWords(p.role)}</td>
                  <td><code>{p.phone_mask}</code></td>
                  <td><IndiaTime iso={p.created_at} /></td>
                  <td>
                    {p.user_id === me?.user.id ? null : (
                      <button type="button" onClick={() => { write.setError(null); setRemoving(p); }}>{T.remove(p.full_name)}</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
      </StateView>
      <h2>{T.invitesTitle}</h2>
      <StateView result={invites} empty={<p>{T.noInvites}</p>}>
        {(data) => (
          <ul>
            {data.items.map((i) => (
              <li key={i.id}>
                <PersonName name={i.invitee_name ?? i.destination_mask} /> — {roleWords(i.role)}, <code>{i.destination_mask}</code>,{' '}
                <IndiaTime iso={i.expires_at} />{' '}
                <button type="button" onClick={() => { write.setError(null); setWithdrawing(i); }}>
                  {T.withdraw(i.invitee_name ?? i.destination_mask)}
                </button>
              </li>
            ))}
          </ul>
        )}
      </StateView>
      <InviteForm kind={membership?.member_kind ?? ''} onSent={invites.reload} />
      <ConfirmDialog open={removing !== null} title={T.removeTitle} confirmLabel={T.removeConfirm} danger
        busy={write.busy} onConfirm={confirmRemove} onCancel={() => setRemoving(null)} error={write.error}>
        <p><strong dir="auto">{removing?.full_name}</strong></p>
        <p>{T.removeBody}</p>
      </ConfirmDialog>
      <ConfirmDialog open={withdrawing !== null} title={T.withdrawTitle} confirmLabel={T.withdrawConfirm} danger
        busy={write.busy} onConfirm={confirmWithdraw} onCancel={() => setWithdrawing(null)} error={write.error}>
        <p><strong dir="auto">{withdrawing?.invitee_name ?? withdrawing?.destination_mask}</strong></p>
        <p>{T.withdrawBody}</p>
      </ConfirmDialog>
    </PageFrame>
  );
}
