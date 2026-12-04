/**
 * MEMBER_JOIN for a lab (plan WEB C3; backend/app/joining/schemas.py:LabJoin — AddressIn, CeRegistration, Location,
 * OpeningHours in app/members/profile.py): its legal name and address, its clinical-establishment registration, its
 * location FROM ITS PINCODE (B5 — never typed coordinates, no map pin: `LabLocation`), its opening hours (the overnight
 * editor of A18), optionally its NABL number and HFR facility id, and its first admin. Checked here only for what a
 * person can fix at once; the API decides the rest and its words are shown as sent.
 */
import { useState, type FormEvent } from 'react';
import { indianMobile } from '../../format/phone';
import { TEXT } from '../../text/en';
import { STATES } from '../../text/india';
import { LOCATION } from '../../text/location';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field, useDirtyGuard } from '../../ui/Field';
import { checkRows, OpeningHoursEditor, splitOvernight, type HoursRow } from '../../ui/OpeningHoursEditor';
import { LabLocation, type PincodePoint } from '../lab/LabLocation';
import type { FormProps } from './Join';
import { AddressFields, addressBody, addressErrors, NO_ADDRESS, type AddressDraft } from './JoinClinicForm';
import { noImplicitSubmit } from '../../ui/form';

const E = TEXT.join.errors;
const REGISTRATION = /^[A-Za-z0-9/._ -]{2,50}$/;
const NABL = /^[A-Za-z0-9/-]{2,30}$/;
const HFR = /^IN[0-9]{10}$/;

export function JoinLabForm({ peek, busy, error, submit }: FormProps) {
  const [legalName, setLegalName] = useState(peek.legal_name);
  const [address, setAddress] = useState<AddressDraft>(NO_ADDRESS);
  const [ce, setCe] = useState({ number: '', state: '' });
  const [point, setPoint] = useState<PincodePoint | null>(null);
  const [hours, setHours] = useState<HoursRow[]>([{ day: 'MON', opens: '', closes: '' }]);
  const [nabl, setNabl] = useState('');
  const [hfr, setHfr] = useState('');
  const [admin, setAdmin] = useState({ full_name: '', phone: '', email: '' });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [dirty, setDirty] = useState(false);
  const guard = useDirtyGuard(dirty && !busy);

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const found: Record<string, string> = addressErrors(address);
    if (legalName.trim().length < 2) found.legalName = E.legalName;
    if (!REGISTRATION.test(ce.number.trim())) found.ceNumber = E.ceNumber;
    if (!ce.state) found.ceState = E.ceState;
    if (!point) found.location = LOCATION.needed;
    const hoursProblem = checkRows(hours);
    if (hoursProblem) found.hours = hoursProblem;
    if (nabl.trim() && !NABL.test(nabl.trim())) found.nabl = E.nabl;
    if (hfr.trim() && !HFR.test(hfr.trim())) found.hfr = E.hfr;
    if (admin.full_name.trim().length < 2) found.adminName = E.adminName;
    const phone = indianMobile(admin.phone);
    if (!phone) found.adminPhone = E.adminPhone;
    if (admin.email.trim() && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(admin.email.trim())) found.email = E.email;
    setErrors(found);
    if (Object.keys(found).length > 0 || !point) return;
    setDirty(false);
    submit({
      kind: 'LAB', legal_name: legalName.trim(), address: addressBody(address),
      ce_registration: { number: ce.number.trim(), state: ce.state },
      // The server's own point for the pincode, exactly as it answered (never typed, never rounded here).
      location: { latitude: point.latitude, longitude: point.longitude },
      opening_hours: splitOvernight(hours),
      ...(nabl.trim() ? { nabl_number: nabl.trim() } : {}),
      ...(hfr.trim() ? { hfr_id: hfr.trim() } : {}),
      admin: { full_name: admin.full_name.trim(), phone, ...(admin.email.trim() ? { email: admin.email.trim() } : {}) },
    });
  }

  return (
    <form noValidate onSubmit={onSubmit} onChange={() => setDirty(true)} onKeyDown={noImplicitSubmit}>
      <Field label={TEXT.join.legalName} hint={TEXT.join.legalNameHint} required error={errors.legalName}>
        {(p) => <input {...p} value={legalName} onChange={(e) => setLegalName(e.target.value)} />}
      </Field>
      <AddressFields value={address} onChange={setAddress} errors={errors} />
      <LabLocation initialPincode={address.pincode.trim()} onPoint={setPoint} error={errors.location ?? null} />
      <fieldset>
        <legend>{TEXT.join.ceTitle}</legend>
        <p className="hint">{TEXT.join.ceHint}</p>
        <Field label={TEXT.join.ceNumber} required error={errors.ceNumber}>
          {(p) => <input {...p} value={ce.number} onChange={(e) => setCe({ ...ce, number: e.target.value })} />}
        </Field>
        <Field label={TEXT.join.ceState} required error={errors.ceState}>
          {(p) => (
            <select {...p} value={ce.state} onChange={(e) => setCe({ ...ce, state: e.target.value })}>
              <option value="">{TEXT.join.choose}</option>
              {STATES.map(([code, name]) => <option key={code} value={code}>{name}</option>)}
            </select>
          )}
        </Field>
      </fieldset>
      <OpeningHoursEditor value={hours} onChange={(rows) => { setDirty(true); setHours(rows); }} error={errors.hours ?? null} />
      <Field label={TEXT.join.nabl} hint={TEXT.join.nablHint} error={errors.nabl}>
        {(p) => <input {...p} value={nabl} onChange={(e) => setNabl(e.target.value)} />}
      </Field>
      <Field label={TEXT.join.hfr} hint={TEXT.join.hfrHint} error={errors.hfr}>
        {(p) => <input {...p} value={hfr} onChange={(e) => setHfr(e.target.value)} />}
      </Field>
      <fieldset>
        <legend>{TEXT.join.adminTitle}</legend>
        <Field label={TEXT.join.adminName} required error={errors.adminName}>
          {(p) => <input {...p} autoComplete="name" value={admin.full_name}
            onChange={(e) => setAdmin({ ...admin, full_name: e.target.value })} />}
        </Field>
        <Field label={TEXT.join.adminPhone} hint={TEXT.join.adminPhoneHint} required error={errors.adminPhone}>
          {(p) => <input {...p} type="tel" inputMode="tel" autoComplete="tel" value={admin.phone}
            onChange={(e) => setAdmin({ ...admin, phone: e.target.value })} />}
        </Field>
        <Field label={TEXT.join.adminEmail} hint={TEXT.join.adminEmailHint} error={errors.email}>
          {(p) => <input {...p} type="email" autoComplete="email" value={admin.email}
            onChange={(e) => setAdmin({ ...admin, email: e.target.value })} />}
        </Field>
      </fieldset>
      <ErrorNotice error={error} />
      <button type="submit" className="primary" disabled={busy}>{busy ? TEXT.join.sending : TEXT.join.send}</button>
      {guard}
    </form>
  );
}
