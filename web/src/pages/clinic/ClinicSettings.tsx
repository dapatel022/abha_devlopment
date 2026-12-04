/**
 * Clinic settings (plan WEB A14; CLINIC_ADMIN only — the page table and the API both say so): whether every doctor may
 * see all the clinic's orders (with "seeing is not acting", amendments-orders §9), the clinic's doctors (add — the
 * network checks each one; "I am this doctor"; deactivate / reactivate with a confirmation), and the software the
 * clinic authorises to order in its name (from the directory; withdraw with a confirmation).
 * Routes: backend/app/members/router_self.py, app/members/authorisations.py (GET /directory/apps).
 */
import { useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { TEXT } from '../../text/en';
import { COUNCILS } from '../../text/india';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { IndiaTime } from '../../ui/IndiaTime';
import { PageFrame } from '../../ui/PageFrame';
import { PersonName } from '../../ui/PersonName';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { Icon } from '../../ui/Icon';
import { answerKnown, useIntentKey } from '../../ui/intent';
import { asApiError, useWrite } from '../../ui/useWrite';

type Doctor = Schemas['DoctorOut'];
type Profile = Pick<Schemas['MemberProfileOut'], 'doctors_see_all_clinic_orders'>;
const T = TEXT.clinicSettings;
const REGISTRATION = /^[A-Za-z0-9/._ -]{2,50}$/;

/**
 * Whether every doctor sees all the clinic's orders — a privacy setting, so it is never shown wrongly (web review r1,
 * Y-4 / API-3): the change is asked first, naming its effect (UX-34); on a definite refusal the box stays as stored
 * and the reason is said; on a lost answer (time-out, network, 5xx — the server may have committed) the stored value is
 * READ AGAIN and shown with "we could not confirm the change". The box always shows the value the server stored.
 */
function Visibility() {
  const profile = useApi<Profile>((signal) => api<Profile>('GET', '/api/v1/members/me', { signal }), [],
    { isEmpty: () => false });
  const [stored, setStored] = useState<boolean | null>(null);
  const [asking, setAsking] = useState<boolean | null>(null);
  const [said, setSaid] = useState<'saved' | 'unconfirmed' | null>(null);
  const write = useWrite();
  const shown = stored ?? Boolean(profile.data?.doctors_see_all_clinic_orders);

  function change() {
    const next = asking;
    if (next === null) return;
    setSaid(null);
    void write.run(async () => {
      try {
        const answer = await api<Profile>('PUT', '/api/v1/members/me/order-visibility',
          { body: { doctors_see_all_clinic_orders: next } });
        setStored(Boolean(answer.doctors_see_all_clinic_orders));
        setAsking(null);
        setSaid('saved');
      } catch (e) {
        if (answerKnown(e)) throw e;
        // Unknown outcome: never guess. Show what is stored now.
        setAsking(null);
        setSaid('unconfirmed');
        try {
          const now = await api<Profile>('GET', '/api/v1/members/me');
          setStored(Boolean(now.doctors_see_all_clinic_orders));
        } catch {
          setStored(null);
          profile.reload();
        }
        throw asApiError(e);
      }
    });
  }

  return (
    <section aria-labelledby="visibility-title">
      <h2 id="visibility-title">{T.visibilityTitle}</h2>
      <StateView result={profile}>
        {() => (
          <>
            <label className="block">
              <input type="checkbox" checked={shown} disabled={write.busy}
                onChange={(e) => { write.setError(null); setAsking(e.target.checked); }} />{' '}
              {T.visibility}
            </label>
            <p className="hint">{T.visibilityOff}</p>
            <p className="notice tone-info">{T.seeingIsNotActing}</p>
            {said === 'saved' ? <p role="status" className="notice tone-ok"><Icon name="check" /> {T.visibilitySaved(shown)}</p> : null}
            {said === 'unconfirmed' ? (
              <div role="alert" className="notice tone-warning">
                <Icon name="alert" /><p>{T.visibilityUnconfirmed(shown)}</p>
              </div>
            ) : asking === null ? <ErrorNotice error={write.error} /> : null}
            <ConfirmDialog open={asking !== null} title={T.visibilityConfirmTitle} confirmLabel={T.visibilityConfirm}
              busy={write.busy} onConfirm={change} onCancel={() => setAsking(null)} error={write.error}>
              <p>{asking ? T.visibilityOnBody : T.visibilityOffBody}</p>
            </ConfirmDialog>
          </>
        )}
      </StateView>
    </section>
  );
}

function Doctors() {
  const doctors = useApi<Schemas['DoctorList']>((signal) => api('GET', '/api/v1/members/me/doctors', { signal }), []);
  const [asking, setAsking] = useState<{ doctor: Doctor; to: boolean } | null>(null);
  const [draft, setDraft] = useState({ full_name: '', council: '', registration_number: '' });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const intent = useIntentKey();
  const act = useWrite();
  const add = useWrite();

  function linkMe(d: Doctor) {
    void act.run(async () => {
      await api('POST', apiPath`/api/v1/members/me/doctors/${d.id}/link-me`);
      doctors.reload();
    });
  }

  function confirmActive() {
    const target = asking;
    if (!target) return;
    void act.run(async () => {
      await api('POST', apiPath`/api/v1/members/me/doctors/${target.doctor.id}/${target.to ? 'reactivate' : 'deactivate'}`);
      setAsking(null);
      doctors.reload();
    });
  }

  function onAdd(e: FormEvent) {
    e.preventDefault();
    const found: Record<string, string> = {};
    if (draft.full_name.trim().length < 2) found.name = TEXT.join.errors.doctorName;
    if (!draft.council) found.council = TEXT.join.errors.council;
    if (!REGISTRATION.test(draft.registration_number.trim())) found.registration = TEXT.join.errors.registration;
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    const body = { full_name: draft.full_name.trim(), council: draft.council,
      registration_number: draft.registration_number.trim() };
    void add.run(async () => {
      await intent.run(body, (idempotencyKey) => api('POST', '/api/v1/members/me/doctors', { body, idempotencyKey }));
      setDraft({ full_name: '', council: '', registration_number: '' });
      doctors.reload();
    });
  }

  return (
    <section aria-labelledby="doctors-title">
      <h2 id="doctors-title">{T.doctorsTitle}</h2>
      <ErrorNotice error={asking ? null : act.error} />
      <StateView result={doctors}>
        {(data) => (
          <div className="table-wrap"><table>
            <caption className="sr-only">{T.doctorsTitle}</caption>
            <thead>
              <tr>
                <th scope="col">{T.columns.name}</th><th scope="col">{T.columns.council}</th>
                <th scope="col">{T.columns.registration}</th><th scope="col">{T.columns.checked}</th>
                <th scope="col">{T.columns.login}</th><th scope="col">{T.columns.active}</th>
                <th scope="col"><span className="sr-only">{T.columns.active}</span></th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((d) => (
                <tr key={d.id}>
                  <td><PersonName name={d.full_name} /></td>
                  <td><code>{d.council}</code></td>
                  <td><code>{d.registration_number}</code></td>
                  <td>{T.verification[d.verification_status] ?? d.verification_status}</td>
                  <td>{d.has_login ? T.hasLogin : T.noLogin}</td>
                  <td>{d.is_active ? T.yes : T.no}</td>
                  <td>
                    {!d.has_login && d.is_active ? (
                      <button type="button" disabled={act.busy} onClick={() => linkMe(d)}>{T.linkMe(d.full_name)}</button>
                    ) : null}{' '}
                    <button type="button" onClick={() => { act.setError(null); setAsking({ doctor: d, to: !d.is_active }); }}>
                      {d.is_active ? T.deactivate(d.full_name) : T.reactivate(d.full_name)}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
      </StateView>
      <form noValidate onKeyDown={noImplicitSubmit} onSubmit={onAdd}>
        <h3>{T.addTitle}</h3>
        <p className="hint">{T.addHint}</p>
        <Field label={T.newName} required error={errors.name}>
          {(p) => <input {...p} value={draft.full_name} onChange={(e) => setDraft({ ...draft, full_name: e.target.value })} />}
        </Field>
        <Field label={T.newCouncil} required error={errors.council}>
          {(p) => (
            <select {...p} value={draft.council} onChange={(e) => setDraft({ ...draft, council: e.target.value })}>
              <option value="">{TEXT.join.choose}</option>
              {COUNCILS.map(([code, name]) => <option key={code} value={code}>{name}</option>)}
            </select>
          )}
        </Field>
        <Field label={T.newRegistration} required error={errors.registration}>
          {(p) => <input {...p} value={draft.registration_number}
            onChange={(e) => setDraft({ ...draft, registration_number: e.target.value })} />}
        </Field>
        <ErrorNotice error={add.error} />
        <button type="submit" className="primary" disabled={add.busy}>{T.add}</button>
      </form>
      <ConfirmDialog open={asking !== null} danger={asking ? !asking.to : false} busy={act.busy}
        title={asking?.to ? T.reactivateTitle : T.deactivateTitle}
        confirmLabel={asking?.to ? T.reactivateConfirm : T.deactivateConfirm}
        onConfirm={confirmActive} onCancel={() => setAsking(null)} error={act.error}>
        <p><strong dir="auto">{asking?.doctor.full_name}</strong></p>
        <p>{asking?.to ? T.reactivateBody : T.deactivateBody}</p>
      </ConfirmDialog>
    </section>
  );
}

function Apps() {
  const granted = useApi<Schemas['AuthorisationList']>((signal) => api('GET', '/api/v1/members/me/app-authorisations',
    { signal }), []);
  const directory = useApi<Schemas['DirectoryApps']>((signal) => api('GET', '/api/v1/directory/apps', { signal }), [],
    { isEmpty: () => false });
  const [chosen, setChosen] = useState('');
  const [withdrawing, setWithdrawing] = useState<Schemas['AuthorisationOut'] | null>(null);
  const intent = useIntentKey();
  const write = useWrite();
  const names = new Map((directory.data?.items ?? []).map((a) => [a.id, a.legal_name]));
  const active = (granted.data?.items ?? []).filter((a) => !a.revoked_at);
  const activeIds = new Set(active.map((a) => a.app_member_id));
  const offered = (directory.data?.items ?? []).filter((a) => !activeIds.has(a.id));
  const nameOf = (id: string) => names.get(id) ?? T.unknownApp;

  function authorise(e: FormEvent) {
    e.preventDefault();
    if (!chosen) return;
    const body = { app_member_id: chosen };
    void write.run(async () => {
      await intent.run(body, (idempotencyKey) => api('POST', '/api/v1/members/me/app-authorisations',
        { body, idempotencyKey }));
      setChosen('');
      granted.reload();
    });
  }

  function confirmWithdraw() {
    const target = withdrawing;
    if (!target) return;
    void write.run(async () => {
      await api('POST', apiPath`/api/v1/members/me/app-authorisations/${target.id}/revoke`);
      setWithdrawing(null);
      granted.reload();
    });
  }

  return (
    <section aria-labelledby="apps-title">
      <h2 id="apps-title">{T.appsTitle}</h2>
      <StateView result={granted} empty={<p>{T.noApps}</p>}>
        {() => (active.length === 0 ? <p>{T.noApps}</p> : (
          <ul>
            {active.map((a) => (
              <li key={a.id}>
                <span dir="auto">{nameOf(a.app_member_id)}</span> — {T.authorisedSince} <IndiaTime iso={a.granted_at} />{' '}
                <button type="button" onClick={() => { write.setError(null); setWithdrawing(a); }}>
                  {T.withdraw(nameOf(a.app_member_id))}
                </button>
              </li>
            ))}
          </ul>
        ))}
      </StateView>
      <form noValidate onKeyDown={noImplicitSubmit} onSubmit={authorise} className="toolbar">
        <Field label={T.appToAuthorise}>
          {(p) => (
            <select {...p} value={chosen} onChange={(e) => setChosen(e.target.value)}>
              <option value="">{TEXT.join.choose}</option>
              {offered.map((a) => <option key={a.id} value={a.id}>{a.legal_name}</option>)}
            </select>
          )}
        </Field>
        <button type="submit" disabled={!chosen || write.busy}>{T.authorise}</button>
      </form>
      {withdrawing ? null : <ErrorNotice error={write.error} />}
      <ConfirmDialog open={withdrawing !== null} title={T.withdrawTitle} confirmLabel={T.withdrawConfirm} danger
        busy={write.busy} onConfirm={confirmWithdraw} onCancel={() => setWithdrawing(null)} error={write.error}>
        <p><strong dir="auto">{withdrawing ? nameOf(withdrawing.app_member_id) : ''}</strong></p>
        <p>{T.withdrawBody}</p>
      </ConfirmDialog>
    </section>
  );
}

export default function ClinicSettings({ title }: { title: string }) {
  return (
    <PageFrame title={title}>
      <Visibility />
      <Doctors />
      <Apps />
    </PageFrame>
  );
}
