/**
 * The lab's profile (plan WEB A18; LAB_ADMIN). Routes: GET/PATCH /api/v1/members/me (backend/app/members/profile.py:
 * ProfileUpdate — only the fields sent change), PUT /members/me/accepting-orders, GET /members/me/eligibility.
 * - Accepting orders: the switch, and every reason the lab list does not show the lab, in words (unknown codes named).
 * - Identity details (legal name, address except line 2, registration — profile.py IDENTITY_FIELDS) changed after
 *   approval pause NEW business until the operator checks again: asked first, naming the effect.
 * - HFR id, NABL number, address line 2 and the webhook address are HELD for the operator (members/service.py
 *   _hold_reviewed_fields): the value in use and the one waiting are shown side by side.
 * - "Accredited" only when the network checked the NABL number (`nabl_verified`), never from the number alone.
 * - Opening hours through OpeningHoursEditor (overnight ranges split at midnight, W-10).
 * - The location comes from a pincode (plan WEB C3, B5: `LabLocation`) — never typed coordinates; it is an identity
 *   field (profile.py IDENTITY_FIELDS), so changing it on an APPROVED lab is asked first, naming the effect.
 */
import { useEffect, useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import type { Schemas } from '../../api/types';
import { LT } from '../../text/lab';
import { TEXT } from '../../text/en';
import { STATES, type IndianState } from '../../text/india';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field, useDirtyGuard } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { Icon } from '../../ui/Icon';
import { checkRows, joinOvernight, OpeningHoursEditor, splitOvernight, type HoursRow } from '../../ui/OpeningHoursEditor';
import { LOCATION } from '../../text/location';
import { LabLocation, type PincodePoint } from './LabLocation';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { asApiError, useWrite } from '../../ui/useWrite';

const T = LT.profile;
type Profile = Schemas['MemberProfileOut'];
type Update = Schemas['ProfileUpdate'];

const PINCODE = /^[1-9][0-9]{5}$/;
const REGISTRATION = /^[A-Za-z0-9/._ -]{2,50}$/;
const HFR = /^IN[0-9]{10}$/;
const NABL = /^[A-Za-z0-9/-]{2,30}$/;

interface Draft {
  legal_name: string; line1: string; line2: string; city: string; district: string; state: string; pincode: string;
  ce_number: string; ce_state: string; hfr_id: string; nabl_number: string; webhook_url: string; hours: HoursRow[];
}

function draftOf(p: Profile): Draft {
  return {
    legal_name: p.legal_name, line1: p.address?.line1 ?? '', line2: p.address?.line2 ?? '', city: p.address?.city ?? '',
    district: p.address?.district ?? '', state: p.address?.state ?? '', pincode: p.address?.pincode ?? '',
    ce_number: p.ce_registration?.number ?? '', ce_state: p.ce_registration?.state ?? '', hfr_id: p.hfr_id ?? '',
    nabl_number: p.nabl_number ?? '', webhook_url: p.webhook_url ?? '', hours: joinOvernight(p.opening_hours ?? []),
  };
}

const orNull = (s: string) => (s.trim() === '' ? null : s.trim());

/** The PATCH body: only what differs from what is stored, and which identity groups that touches. */
function changesOf(p: Profile, d: Draft): { body: Update; identity: string[] } {
  const body: Update = {};
  const identity: string[] = [];
  const was = draftOf(p);
  if (d.legal_name.trim() !== was.legal_name) { body.legal_name = d.legal_name.trim(); identity.push('legal_name'); }
  const addressKeys = ['line1', 'line2', 'city', 'district', 'state', 'pincode'] as const;
  if (addressKeys.some((k) => d[k].trim() !== was[k])) {
    body.address = { line1: d.line1.trim(), line2: orNull(d.line2), city: d.city.trim(), district: orNull(d.district),
      state: d.state as IndianState, pincode: d.pincode.trim() };
    if (addressKeys.some((k) => k !== 'line2' && d[k].trim() !== was[k])) identity.push('address');
  }
  if (d.ce_number.trim() !== was.ce_number || d.ce_state !== was.ce_state) {
    body.ce_registration = { number: d.ce_number.trim(), state: d.ce_state as IndianState };
    identity.push('ce_registration');
  }
  if (d.hfr_id.trim() !== was.hfr_id) body.hfr_id = orNull(d.hfr_id);
  if (d.nabl_number.trim() !== was.nabl_number) body.nabl_number = orNull(d.nabl_number);
  if (d.webhook_url.trim() !== was.webhook_url && d.webhook_url.trim() !== '') body.webhook_url = d.webhook_url.trim();
  const hours = splitOvernight(d.hours);
  if (JSON.stringify(hours) !== JSON.stringify(p.opening_hours ?? [])) body.opening_hours = hours;
  return { body, identity };
}

function checkDraft(d: Draft): Record<string, string> {
  const e: Record<string, string> = {};
  const E = T.errors;
  if (d.legal_name.trim().length < 2) e.legal_name = E.legalName;
  if (d.line1.trim().length < 2) e.line1 = E.line1;
  if (d.city.trim().length < 2) e.city = E.city;
  if (!d.state) e.state = E.state;
  if (!PINCODE.test(d.pincode.trim())) e.pincode = E.pincode;
  if (!REGISTRATION.test(d.ce_number.trim())) e.ce_number = E.ceNumber;
  if (!d.ce_state) e.ce_state = E.ceState;
  if (d.hfr_id.trim() && !HFR.test(d.hfr_id.trim())) e.hfr_id = E.hfr;
  if (d.nabl_number.trim() && !NABL.test(d.nabl_number.trim())) e.nabl_number = E.nabl;
  if (d.webhook_url.trim() && !/^https:\/\//.test(d.webhook_url.trim())) e.webhook_url = E.webhook;
  const hours = checkRows(d.hours);
  if (hours) e.hours = hours;
  return e;
}

function Accepting({ profile, onChanged }: { profile: Profile; onChanged: () => void }) {
  const eligibility = useApi<Schemas['EligibilityOut']>((signal) => api('GET', '/api/v1/members/me/eligibility', { signal }),
    [profile.accepting_orders], { isEmpty: () => false });
  const [said, setSaid] = useState<boolean | null>(null);
  const write = useWrite();
  const on = Boolean(profile.accepting_orders);
  function toggle(next: boolean) {
    setSaid(null);
    void write.run(async () => {
      try {
        const out = await api<Profile>('PUT', '/api/v1/members/me/accepting-orders', { body: { accepting: next } });
        setSaid(Boolean(out.accepting_orders));
      } finally {
        onChanged();   // a lost answer is never guessed: the stored value is read again either way (Y-4)
      }
    });
  }
  return (
    <section aria-labelledby="accepting">
      <h2 id="accepting">{T.acceptingTitle}</h2>
      <label className="block">
        <input type="checkbox" checked={on} disabled={write.busy} onChange={(e) => toggle(e.target.checked)} />{' '}
        {T.accepting}
      </label>
      <p className="hint">{T.acceptingHint}</p>
      <p className={`notice tone-${on ? 'ok' : 'warning'}`}><Icon name={on ? 'check' : 'alert'} /> {on ? T.acceptingOn : T.acceptingOff}</p>
      {said !== null ? <p role="status" className="notice tone-ok"><Icon name="check" /> {T.acceptingSaved(said)}</p> : null}
      <ErrorNotice error={write.error} />
      <div data-testid="eligibility">
        <StateView result={eligibility}>
          {(data) => (data.can_receive_orders ? <p><Icon name="check" /> {T.listed}</p> : (
            <>
              <p>{T.notListed}</p>
              <ul>
                {data.reasons.map((r) => <li key={r}>{T.eligibilityReasons[r] ?? T.unknownReason(r)}</li>)}
              </ul>
            </>
          ))}
        </StateView>
      </div>
    </section>
  );
}

function Held({ profile }: { profile: Profile }) {
  const pending = (profile.pending_changes ?? {}) as Record<string, unknown>;
  const rows: Array<[string, string | null, string]> = [];
  const now: Record<string, string | null> = { hfr_id: profile.hfr_id, nabl_number: profile.nabl_number ?? null,
    address_line2: profile.address?.line2 ?? null };
  for (const key of ['hfr_id', 'nabl_number', 'address_line2']) {
    const next = pending[key];
    if (typeof next === 'string') rows.push([key, now[key] ?? null, next]);
  }
  if (profile.pending_webhook_url) rows.push(['webhook_url', profile.webhook_url ?? null, profile.pending_webhook_url]);
  if (rows.length === 0) return null;
  return (
    <section aria-labelledby="held" data-testid="held-changes" className="notice tone-info">
      <h2 id="held">{T.pendingTitle}</h2>
      <p>{T.pendingExplain}</p>
      <ul>
        {rows.map(([key, inUse, next]) => (
          <li key={key}>{T.pendingRow(T.heldNames[key] ?? key, inUse ?? T.nothingInUse, next)}</li>
        ))}
      </ul>
    </section>
  );
}

function Accreditation({ profile }: { profile: Profile }) {
  if (profile.nabl_verified) return <p className="notice tone-ok"><Icon name="check" /> {T.accreditedYes}</p>;
  if (profile.nabl_number) return <p className="notice tone-info"><Icon name="info" /> {T.accreditedNo(profile.nabl_number)}</p>;
  return <p className="muted">{T.accreditedNone}</p>;
}

function Details({ profile, onSaved }: { profile: Profile; onSaved: () => void }) {
  const [draft, setDraft] = useState<Draft>(() => draftOf(profile));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [asking, setAsking] = useState<{ body: Update; identity: string[] } | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const write = useWrite();
  useEffect(() => { setDraft(draftOf(profile)); }, [profile]);
  const { body: pendingBody } = changesOf(profile, draft);
  const dirty = Object.keys(pendingBody).length > 0;
  const guard = useDirtyGuard(dirty && !write.busy);
  const set = (patch: Partial<Draft>) => { setSaid(null); setDraft({ ...draft, ...patch }); };

  function send(body: Update) {
    void write.run(async () => {
      try {
        await api<Profile>('PATCH', '/api/v1/members/me', { body });
      } catch (e) {
        const err = asApiError(e);
        if (err.code === 'HFR_ID_IN_USE') {
          setAsking(null);
          setErrors({ hfr_id: T.errors.hfrInUse });
          return;
        }
        throw err;
      }
      setAsking(null);
      setSaid(T.saved);
      onSaved();
    });
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const found = checkDraft(draft);
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    const changes = changesOf(profile, draft);
    if (Object.keys(changes.body).length === 0) { setSaid(T.noChange); return; }
    if (changes.identity.length > 0 && profile.verification_status === 'APPROVED') {
      write.setError(null);
      setAsking(changes);
      return;
    }
    send(changes.body);
  }

  const text = (key: keyof Draft, label: string, opts: { required?: boolean; hint?: string } = {}) => (
    <Field label={label} hint={opts.hint} required={opts.required} error={errors[key]}>
      {(p) => <input {...p} value={draft[key] as string} onChange={(e) => set({ [key]: e.target.value } as Partial<Draft>)} />}
    </Field>
  );
  const stateSelect = (key: 'state' | 'ce_state', label: string) => (
    <Field label={label} required error={errors[key]}>
      {(p) => (
        <select {...p} value={draft[key]} onChange={(e) => set({ [key]: e.target.value } as Partial<Draft>)}>
          <option value="">{TEXT.join.choose}</option>
          {STATES.map(([code, name]) => <option key={code} value={code}>{name}</option>)}
        </select>
      )}
    </Field>
  );

  return (
    <form noValidate onKeyDown={noImplicitSubmit} onSubmit={submit} aria-labelledby="details">
      <h2 id="details">{T.detailsTitle}</h2>
      {text('legal_name', T.legalName, { required: true })}
      {text('line1', T.line1, { required: true })}
      {text('line2', T.line2)}
      {text('city', T.city, { required: true })}
      {text('district', T.district)}
      {stateSelect('state', T.state)}
      {text('pincode', T.pincode, { required: true })}
      {text('ce_number', T.ceNumber, { required: true })}
      {stateSelect('ce_state', T.ceState)}
      {text('hfr_id', T.hfr, { hint: T.hfrHint })}
      {text('nabl_number', T.nabl, { hint: T.nablHint })}
      {text('webhook_url', T.webhook, { hint: T.webhookHint })}
      <p className="hint">{T.heldNote}</p>
      <h3>{T.hoursTitle}</h3>
      <OpeningHoursEditor value={draft.hours} onChange={(hours) => set({ hours })} error={errors.hours} />
      <ErrorNotice error={asking ? null : write.error} />
      {said ? <p role="status" className="notice tone-ok"><Icon name="check" /> {said}</p> : null}
      <button type="submit" className="primary" disabled={write.busy}>{T.save}</button>
      <ConfirmDialog open={asking !== null} title={T.identityTitle} confirmLabel={T.identityConfirm} busy={write.busy}
        onConfirm={() => asking && send(asking.body)} onCancel={() => setAsking(null)} error={write.error}>
        <p>{T.identityBody((asking?.identity ?? []).map((k) => T.identityFields[k] ?? k).join(', '))}</p>
      </ConfirmDialog>
      {guard}
    </form>
  );
}

/** The lab's location from a pincode (C3): looked up, then "Use this location" — asked first on an APPROVED lab. */
function LocationSection({ profile, onSaved }: { profile: Profile; onSaved: () => void }) {
  const [point, setPoint] = useState<PincodePoint | null>(null);
  const [asking, setAsking] = useState(false);
  const [saved, setSaved] = useState(false);
  const write = useWrite();
  function save() {
    if (!point) return;
    void write.run(async () => {
      await api<Profile>('PATCH', '/api/v1/members/me',
        { body: { location: { latitude: point.latitude, longitude: point.longitude } } satisfies Update });
      setAsking(false);
      setSaved(true);
      onSaved();
    });
  }
  function use() {
    setSaved(false);
    write.setError(null);
    if (profile.verification_status === 'APPROVED') setAsking(true);
    else save();
  }
  return (
    <section aria-labelledby="location">
      <h2 id="location">{LOCATION.title}</h2>
      <p>{profile.location ? LOCATION.current(String(profile.location.latitude), String(profile.location.longitude))
        : LOCATION.none}</p>
      <LabLocation initialPincode={profile.address?.pincode ?? ''} onPoint={(next) => { setSaved(false); setPoint(next); }} />
      {point ? <button type="button" className="primary" disabled={write.busy} onClick={use}>{LOCATION.use}</button> : null}
      {asking ? null : <ErrorNotice error={write.error} />}
      {saved ? <p role="status" className="notice tone-ok"><Icon name="check" /> {LOCATION.saved}</p> : null}
      <ConfirmDialog open={asking} title={LOCATION.askTitle} confirmLabel={LOCATION.askConfirm} busy={write.busy}
        onConfirm={save} onCancel={() => setAsking(false)} error={write.error}>
        <p>{LOCATION.askBody}</p>
      </ConfirmDialog>
    </section>
  );
}

export default function LabProfile({ title }: { title: string }) {
  // keepOnReload: a save re-reads the profile without unmounting the sections ("Saved." stays) — plan WEB D1.
  const profile = useApi<Profile>((signal) => api('GET', '/api/v1/members/me', { signal }), [],
    { isEmpty: () => false, keepOnReload: true });
  return (
    <PageFrame title={title}>
      <StateView result={profile}>
        {(p) => (
          <>
            <Accepting profile={p} onChanged={profile.reload} />
            <Held profile={p} />
            <Accreditation profile={p} />
            <LocationSection profile={p} onSaved={profile.reload} />
            <Details profile={p} onSaved={profile.reload} />
          </>
        )}
      </StateView>
    </PageFrame>
  );
}
