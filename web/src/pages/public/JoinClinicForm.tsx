/**
 * MEMBER_JOIN for a clinic: its profile, at least one doctor (council + registration), and its first admin, who may say
 * "I am doctor N" (backend/app/joining/schemas.py:ClinicJoin; DoctorCreate and AddressIn in app/members/profile.py).
 * Checked here only for what a person can fix at once; the API decides the rest and its words are shown as sent.
 */
import { useState, type FormEvent } from 'react';
import { indianMobile } from '../../format/phone';
import { TEXT } from '../../text/en';
import { COUNCILS, STATES } from '../../text/india';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field, useDirtyGuard } from '../../ui/Field';
import type { FormProps } from './Join';
import { noImplicitSubmit } from '../../ui/form';

interface DoctorDraft { full_name: string; council: string; registration_number: string }
const NO_DOCTOR: DoctorDraft = { full_name: '', council: '', registration_number: '' };
const REGISTRATION = /^[A-Za-z0-9/._ -]{2,50}$/;
const E = TEXT.join.errors;

export interface AddressDraft { line1: string; line2: string; city: string; district: string; state: string;
  pincode: string }
export const NO_ADDRESS: AddressDraft = { line1: '', line2: '', city: '', district: '', state: '', pincode: '' };

export function addressErrors(a: AddressDraft): Record<string, string> {
  const errors: Record<string, string> = {};
  if (!a.line1.trim()) errors.line1 = E.line1;
  if (!a.city.trim()) errors.city = E.city;
  if (!a.state) errors.state = E.state;
  if (!/^[1-9]\d{5}$/.test(a.pincode.trim())) errors.pincode = E.pincode;
  return errors;
}

export function addressBody(a: AddressDraft): Record<string, string> {
  return { line1: a.line1.trim(), ...(a.line2.trim() ? { line2: a.line2.trim() } : {}), city: a.city.trim(),
    ...(a.district.trim() ? { district: a.district.trim() } : {}), state: a.state, pincode: a.pincode.trim() };
}

export function AddressFields({ value, onChange, errors }: {
  value: AddressDraft; onChange(next: AddressDraft): void; errors: Record<string, string>;
}) {
  const set = (k: keyof AddressDraft) => (e: { target: { value: string } }) => onChange({ ...value, [k]: e.target.value });
  return (
    <fieldset>
      <legend>{TEXT.join.address}</legend>
      <Field label={TEXT.join.line1} required error={errors.line1}>
        {(p) => <input {...p} autoComplete="address-line1" value={value.line1} onChange={set('line1')} />}
      </Field>
      <Field label={TEXT.join.line2}>
        {(p) => <input {...p} autoComplete="address-line2" value={value.line2} onChange={set('line2')} />}
      </Field>
      <Field label={TEXT.join.city} required error={errors.city}>
        {(p) => <input {...p} autoComplete="address-level2" value={value.city} onChange={set('city')} />}
      </Field>
      <Field label={TEXT.join.district}>
        {(p) => <input {...p} value={value.district} onChange={set('district')} />}
      </Field>
      <Field label={TEXT.join.state} required error={errors.state}>
        {(p) => (
          <select {...p} value={value.state} onChange={set('state')}>
            <option value="">{TEXT.join.choose}</option>
            {STATES.map(([code, name]) => <option key={code} value={code}>{name}</option>)}
          </select>
        )}
      </Field>
      <Field label={TEXT.join.pincode} required error={errors.pincode}>
        {(p) => <input {...p} inputMode="numeric" autoComplete="postal-code" value={value.pincode}
          onChange={set('pincode')} />}
      </Field>
    </fieldset>
  );
}

export function JoinClinicForm({ peek, busy, error, submit }: FormProps) {
  const [legalName, setLegalName] = useState(peek.legal_name);
  const [address, setAddress] = useState<AddressDraft>(NO_ADDRESS);
  const [doctors, setDoctors] = useState<DoctorDraft[]>([NO_DOCTOR]);
  const [admin, setAdmin] = useState({ full_name: '', phone: '', email: '' });
  const [iAm, setIAm] = useState('');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [dirty, setDirty] = useState(false);
  const guard = useDirtyGuard(dirty && !busy);

  const setDoctor = (i: number, k: keyof DoctorDraft, v: string) => {
    setDirty(true);
    setDoctors((all) => all.map((d, j) => (j === i ? { ...d, [k]: v } : d)));
  };

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    const found: Record<string, string> = addressErrors(address);
    if (legalName.trim().length < 2) found.legalName = E.legalName;
    doctors.forEach((d, i) => {
      if (d.full_name.trim().length < 2) found[`doctor${i}.name`] = E.doctorName;
      if (!d.council) found[`doctor${i}.council`] = E.council;
      if (!REGISTRATION.test(d.registration_number.trim())) found[`doctor${i}.registration`] = E.registration;
    });
    if (admin.full_name.trim().length < 2) found.adminName = E.adminName;
    const phone = indianMobile(admin.phone);
    if (!phone) found.adminPhone = E.adminPhone;
    if (admin.email.trim() && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(admin.email.trim())) found.email = E.email;
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    setDirty(false);
    submit({
      kind: 'CLINIC', legal_name: legalName.trim(), address: addressBody(address),
      doctors: doctors.map((d) => ({ full_name: d.full_name.trim(), council: d.council,
        registration_number: d.registration_number.trim() })),
      admin: { full_name: admin.full_name.trim(), phone, ...(admin.email.trim() ? { email: admin.email.trim() } : {}),
        ...(iAm !== '' ? { doctor_index: Number(iAm) } : {}) },
    });
  }

  return (
    <form noValidate onSubmit={onSubmit} onChange={() => setDirty(true)} onKeyDown={noImplicitSubmit}>
      <Field label={TEXT.join.legalName} hint={TEXT.join.legalNameHint} required error={errors.legalName}>
        {(p) => <input {...p} value={legalName} onChange={(e) => setLegalName(e.target.value)} />}
      </Field>
      <AddressFields value={address} onChange={setAddress} errors={errors} />
      <fieldset>
        <legend>{TEXT.join.doctorsTitle}</legend>
        <p className="hint">{TEXT.join.doctorsHint}</p>
        {doctors.map((d, i) => (
          // The list only grows or shrinks at its end, so the position is a stable key.
          <div key={i} className="doctor-entry">
            <Field label={TEXT.join.doctorName(i + 1)} required error={errors[`doctor${i}.name`]}>
              {(p) => <input {...p} value={d.full_name} onChange={(e) => setDoctor(i, 'full_name', e.target.value)} />}
            </Field>
            <Field label={TEXT.join.doctorCouncil(i + 1)} required error={errors[`doctor${i}.council`]}>
              {(p) => (
                <select {...p} value={d.council} onChange={(e) => setDoctor(i, 'council', e.target.value)}>
                  <option value="">{TEXT.join.choose}</option>
                  {COUNCILS.map(([code, name]) => <option key={code} value={code}>{name}</option>)}
                </select>
              )}
            </Field>
            <Field label={TEXT.join.doctorRegistration(i + 1)} required error={errors[`doctor${i}.registration`]}>
              {(p) => <input {...p} value={d.registration_number}
                onChange={(e) => setDoctor(i, 'registration_number', e.target.value)} />}
            </Field>
            {doctors.length > 1 && i === doctors.length - 1 ? (
              <button type="button" onClick={() => { setDoctors((all) => all.slice(0, -1)); setIAm(''); }}>
                {TEXT.join.removeDoctor(i + 1)}
              </button>
            ) : null}
          </div>
        ))}
        {doctors.length < 50 ? (
          <button type="button" onClick={() => setDoctors((all) => [...all, NO_DOCTOR])}>{TEXT.join.addDoctor}</button>
        ) : null}
      </fieldset>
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
        <Field label={TEXT.join.iAmDoctor}>
          {(p) => (
            <select {...p} value={iAm} onChange={(e) => setIAm(e.target.value)}>
              <option value="">{TEXT.join.notADoctor}</option>
              {doctors.map((_, i) => <option key={i} value={String(i)}>{TEXT.join.iAmDoctorN(i + 1)}</option>)}
            </select>
          )}
        </Field>
      </fieldset>
      <ErrorNotice error={error} />
      <button type="submit" className="primary" disabled={busy}>{busy ? TEXT.join.sending : TEXT.join.send}</button>
      {guard}
    </form>
  );
}
