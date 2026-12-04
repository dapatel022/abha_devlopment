/**
 * A new lab order (plan WEB A11; POST /api/v1/orders, backend/app/orders/schemas.py:OrderCreate). A DOCTOR session
 * omits `doctor_id` (the API uses the doctor's own record, app/orders/service.py ~l.630); staff and admins pick the
 * doctor. Birth date OR age, exactly one. One Idempotency-Key per intent, reused on a retry; the button is disabled
 * while the order is being placed. The lab list renders in the server's order (LabPicker). Nothing is saved as a
 * draft; leaving with typed input asks first.
 *
 * ★ No order leaves without a review step (web review r1, Y-1): Enter in a text field never submits; "Review order"
 *   shows the patient, the mobile number read back in groups, the tests, urgency, doctor and lab, and only "Place order"
 *   on that screen sends. The mobile number is typed twice; a mismatch blocks the review.
 */
import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { Link, useNavigate } from 'react-router';
import { api } from '../../api/client';
import { withQuery } from '../../api/path';
import { ApiError } from '../../api/errors';
import type { Schemas, Urgency } from '../../api/types';
import { useSession } from '../../auth/SessionProvider';
import { groupedMobile, indianMobile } from '../../format/phone';
import { formatDateOnly, shiftDate, todayInIndia } from '../../format/time';
import { TEXT } from '../../text/en';
import { URGENCY_TEXT } from '../../text/statuses';
import { Badge } from '../../ui/Badge';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { useIntentKey } from '../../ui/intent';
import { useLostAnswer } from '../../ui/lostAnswer';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { noImplicitSubmit } from '../../ui/form';
import { Field, useDirtyGuard } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { asApiError, messageOf, useWrite } from '../../ui/useWrite';
import { formatOrderCode } from '../../format/codes';
import { LabPicker } from './LabPicker';

type CatalogueTest = Schemas['CatalogueTestOut'];
type Sex = Schemas['Sex'];
type TriState = Schemas['TriState'];
type Pregnancy = Schemas['Pregnancy'];
type Mode = 'PATIENT_CHOSE_IN_CLINIC' | 'DOCTOR_PRESELECTED' | 'ASK_PATIENT';
const T = TEXT.newOrder;
const E = T.errors;
const MODES = Object.keys(T.modes) as Mode[];
const URGENCIES: Urgency[] = ['ROUTINE', 'URGENT'];

/** Clashes the API would refuse (COMPONENT_IN_PANEL, PANELS_OVERLAP — app/catalogue/lab_list.py), named in words. */
export function testClashes(chosen: string[], catalogue: Map<string, CatalogueTest>): string[] {
  const name = (code: string) => catalogue.get(code)?.name ?? code;
  const panels = chosen.filter((c) => (catalogue.get(c)?.components.length ?? 0) > 0);
  const found: string[] = [];
  for (const code of chosen) {
    for (const panel of panels) {
      if (panel !== code && catalogue.get(panel)!.components.includes(code)) found.push(T.inPanel(name(code), name(panel)));
    }
  }
  panels.forEach((a, i) => {
    for (const b of panels.slice(i + 1)) {
      const inA = new Set(catalogue.get(a)!.components);
      if (catalogue.get(b)!.components.some((c) => inA.has(c))) found.push(T.panelsOverlap(name(a), name(b)));
    }
  });
  return found;
}

/** A refusal a person can fix lands on its field (API-8): the API's field path → this form's field. */
export function fieldOf(e: ApiError): string | null {
  if (!e.field) return null;
  if (e.field === 'clinical_note') return 'note';
  if (e.field === 'tests' || e.field.startsWith('tests')) return 'tests';
  if (e.field === 'doctor_id') return 'doctor';
  if (e.field === 'patient.phone') return 'phone';
  if (e.field === 'patient.full_name') return 'name';
  if (e.field === 'patient.age_years') return 'age';
  if (e.field === 'patient' || e.field === 'patient.birth_date') return 'birth';
  if (e.field === 'lmp_date') return 'lmp';
  if (e.field === 'lab_choice.lab_id' || e.field === 'lab_id') return 'lab';
  return null;
}

function NotSendable({ reasons, fallback }: { reasons: string[] | null; fallback: string }) {
  return (
    <div role="alert" className="notice tone-warning">
      <Icon name="alert" />
      <p>{T.notSendable}</p>
      {reasons && reasons.length > 0
        ? <ul>{reasons.map((r) => <li key={r}>{T.sendability[r] ?? r}</li>)}</ul>
        : <p>{fallback}</p>}
    </div>
  );
}

export default function NewOrder({ title }: { title: string }) {
  const { role } = useSession();
  const navigate = useNavigate();
  const picksDoctor = role !== 'DOCTOR';
  const catalogue = useApi<Schemas['CataloguePage']>((signal) => api('GET', '/api/v1/catalogue/tests', { signal }), []);
  const doctors = useApi<Schemas['DoctorList']>((signal) => (picksDoctor
    ? api<Schemas['DoctorList']>('GET', '/api/v1/members/me/doctors', { signal })
    : Promise.resolve({ items: [] })), [picksDoctor], { isEmpty: () => false });
  const verified = (doctors.data?.items ?? []).filter((d) => d.is_active && d.verification_status === 'APPROVED');
  const byCode = useMemo(() => new Map((catalogue.data?.items ?? []).map((t) => [t.code, t])), [catalogue.data]);

  const [doctorId, setDoctorId] = useState('');
  const [patient, setPatient] = useState({ full_name: '', phone: '', phoneAgain: '', birth_date: '', age: '' });
  const [sex, setSex] = useState<Sex | ''>('');
  const [tests, setTests] = useState<string[]>([]);
  const [testFilter, setTestFilter] = useState('');
  const [urgency, setUrgency] = useState<Urgency>('ROUTINE');
  const [fasting, setFasting] = useState<TriState | ''>('');
  const [pregnancy, setPregnancy] = useState<Pregnancy | ''>('');
  const [lmp, setLmp] = useState('');
  const [note, setNote] = useState('');
  const [mode, setMode] = useState<Mode | ''>('');
  const [lab, setLab] = useState<{ id: string; name: string } | null>(null);
  const [agreed, setAgreed] = useState(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [blocked, setBlocked] = useState<{ reasons: string[] | null; message: string } | null>(null);
  const [dirty, setDirty] = useState(false);
  const [created, setCreated] = useState<{ id: string; ref: string } | null>(null);
  const [reviewing, setReviewing] = useState<{ body: Record<string, unknown>; phone: string } | null>(null);
  const [focusError, setFocusError] = useState(0);
  const formRef = useRef<HTMLFormElement>(null);
  const intent = useIntentKey();
  const lost = useLostAnswer<true>();
  const write = useWrite();
  const guard = useDirtyGuard(dirty);
  const today = todayInIndia();
  // Open the new order once the form is no longer "dirty" (the leave-warning must not stop this move); the next page
  // says it was placed (UX-33).
  useEffect(() => {
    if (created && !dirty) navigate(`/orders/${created.id}`, { replace: true, state: { placed: created.ref } });
  }, [created, dirty, navigate]);
  // A failed review: focus the first field in error (UX-16).
  useEffect(() => {
    if (focusError === 0) return;
    formRef.current?.querySelector<HTMLElement>('[aria-invalid="true"], fieldset[data-invalid="true"] input')?.focus();
  }, [focusError]);
  const clashes = testClashes(tests, byCode);

  const touch = () => setDirty(true);
  const toggleTest = (code: string) => {
    touch();
    setLab(null);
    setTests((all) => (all.includes(code) ? all.filter((c) => c !== code) : [...all, code]));
  };

  function validate(): { found: Record<string, string>; phone: string | null } {
    const found: Record<string, string> = {};
    if (picksDoctor && !doctorId) found.doctor = E.doctor;
    if (patient.full_name.trim().length < 2) found.name = E.patientName;
    const phone = indianMobile(patient.phone);
    if (!phone) found.phone = E.patientPhone;
    else if (indianMobile(patient.phoneAgain) !== phone) found.phoneAgain = E.phoneAgain;
    if (!sex) found.sex = E.sex;
    const birth = patient.birth_date.trim();
    const hasBirth = birth !== '';
    const hasAge = patient.age.trim() !== '';
    if (hasBirth && hasAge) found.birth = E.both;
    else if (!hasBirth && !hasAge) found.birth = E.neither;
    else if (hasAge && (!/^\d{1,3}$/.test(patient.age.trim()) || Number(patient.age) > 130)) found.age = E.age;
    else if (hasBirth && birth > today) found.birth = E.birthFuture;
    else if (hasBirth && birth < shiftDate(today, -Math.round(130 * 365.25))) found.birth = E.birthTooOld;
    if (sex === 'FEMALE' && lmp && (lmp > today || lmp < shiftDate(today, -366))) found.lmp = E.lmpRange;
    if (tests.length === 0) found.tests = E.tests;
    if (!mode) found.mode = E.mode;
    if (mode && mode !== 'ASK_PATIENT' && !lab) found.lab = E.lab;
    return { found, phone };
  }

  /** "Review order": check everything, then show the summary. Nothing is sent from here. */
  function onReview(e: FormEvent) {
    e.preventDefault();
    if (write.busy) return;
    setBlocked(null);
    const { found, phone } = validate();
    setErrors(found);
    if (Object.keys(found).length > 0 || clashes.length > 0 || !mode || !phone) {
      setFocusError((n) => n + 1);
      return;
    }
    const patientBody = {
      full_name: patient.full_name.trim(), phone, sex,
      ...(patient.birth_date.trim() ? { birth_date: patient.birth_date.trim() } : { age_years: Number(patient.age) }),
    };
    const body = {
      order_kind: 'LAB',
      ...(picksDoctor ? { doctor_id: doctorId } : {}),
      patient: patientBody, tests, urgency,
      ...(note.trim() ? { clinical_note: note.trim() } : {}),
      ...(fasting ? { fasting } : {}),
      ...(sex === 'FEMALE' && pregnancy ? { pregnancy } : {}),
      ...(sex === 'FEMALE' && lmp ? { lmp_date: lmp } : {}),
      lab_choice: { mode, ...(mode !== 'ASK_PATIENT' && lab ? { lab_id: lab.id } : {}),
        patient_agreed: mode === 'DOCTOR_PRESELECTED' && agreed },
    };
    write.setError(null);
    setReviewing({ body, phone });
  }

  /** "Place order" on the review screen: the only press that sends. */
  function place() {
    const target = reviewing;
    if (!target || write.busy) return;
    const { body } = target;
    // API2-9: after a lost answer, a CHANGED order is held once with a warning — never a silent second order.
    if (!lost.maySend(body)) return;
    void write.run(async () => {
      try {
        // One intent = one key: a retry after a lost answer reuses it, so it never places a second order (Y-3).
        const out = await intent.run(body, (idempotencyKey) => api<Schemas['OrderCreated']>('POST', '/api/v1/orders',
          { body, idempotencyKey }));
        lost.settle(body, true);
        setReviewing(null);
        setDirty(false);
        setCreated({ id: out.id, ref: formatOrderCode(out.short_ref) });
      } catch (err) {
        lost.settle(body, true, err);
        const apiErr = asApiError(err);
        const field = fieldOf(apiErr);
        if (apiErr.code === 'SENDER_NOT_SENDABLE') {
          let reasons: string[] | null = null;
          try {
            const answer = await api<Schemas['SendabilityOut']>('GET', withQuery('/api/v1/members/me/sendability',
              { doctor_id: picksDoctor && doctorId ? doctorId : undefined }));
            reasons = answer.reasons.filter((r) => picksDoctor || r !== 'DOCTOR_REQUIRED');
          } catch { reasons = null; }
          setReviewing(null);
          setBlocked({ reasons, message: apiErr.message });
          return;
        }
        if (field) {
          setReviewing(null);
          setErrors((all) => ({ ...all, [field]: messageOf(apiErr) }));
          setFocusError((n) => n + 1);
          return;
        }
        throw apiErr;
      }
    });
  }

  const reviewDoctor = picksDoctor ? verified.find((d) => d.id === doctorId)?.full_name ?? '' : T.reviewYou;
  const failedReview = Object.keys(errors).length > 0;

  const shownTests = (catalogue.data?.items ?? []).filter((t) => !testFilter.trim()
    || t.name.toLowerCase().includes(testFilter.trim().toLowerCase()) || t.code.toLowerCase().includes(testFilter.trim().toLowerCase()));

  return (
    <PageFrame title={title}>
      <form ref={formRef} noValidate onSubmit={onReview} onChange={touch} onKeyDown={noImplicitSubmit}>
        <fieldset>
          <legend>{T.doctorTitle}</legend>
          {picksDoctor ? (
            <StateView result={doctors}>
              {() => (
                <Field label={T.doctor} hint={T.doctorHint} required error={errors.doctor}>
                  {(p) => (
                    <select {...p} value={doctorId} onChange={(e) => setDoctorId(e.target.value)}>
                      <option value="">{TEXT.join.choose}</option>
                      {verified.map((d) => <option key={d.id} value={d.id}>{d.full_name}</option>)}
                    </select>
                  )}
                </Field>
              )}
            </StateView>
          ) : <p>{T.inYourName}</p>}
        </fieldset>

        <fieldset>
          <legend>{T.patientTitle}</legend>
          <Field label={T.patientName} required error={errors.name}>
            {(p) => <input {...p} autoComplete="off" value={patient.full_name}
              onChange={(e) => setPatient({ ...patient, full_name: e.target.value })} />}
          </Field>
          <Field label={T.patientPhone} hint={T.patientPhoneHint} required error={errors.phone}>
            {(p) => <input {...p} type="tel" inputMode="tel" autoComplete="off" value={patient.phone}
              onChange={(e) => setPatient({ ...patient, phone: e.target.value })} />}
          </Field>
          <Field label={T.patientPhoneAgain} hint={T.patientPhoneAgainHint} required error={errors.phoneAgain}>
            {(p) => <input {...p} type="tel" inputMode="tel" autoComplete="off" value={patient.phoneAgain}
              onChange={(e) => setPatient({ ...patient, phoneAgain: e.target.value })} />}
          </Field>
          <fieldset className="inline" aria-describedby={errors.sex ? 'sex-error' : undefined}
            data-invalid={errors.sex ? 'true' : undefined}>
            <legend>{T.sex} <span aria-hidden="true">*</span><span className="sr-only">{TEXT.form.required}</span></legend>
            {(Object.keys(T.sexes) as Sex[]).map((s) => (
              <label key={s}><input type="radio" name="sex" checked={sex === s}
                onChange={() => { setSex(s); if (s === 'MALE') { setPregnancy(''); setLmp(''); } }} /> {T.sexes[s]}</label>
            ))}
            {errors.sex ? <p id="sex-error" className="field-error"><Icon name="alert" /> {errors.sex}</p> : null}
          </fieldset>
          <Field label={T.birthDate} hint={T.birthOrAge} error={errors.birth}>
            {(p) => <input {...p} type="date" max={today} value={patient.birth_date}
              onChange={(e) => setPatient({ ...patient, birth_date: e.target.value })} />}
          </Field>
          <Field label={T.age} hint={T.birthOrAge} error={errors.age}>
            {(p) => <input {...p} inputMode="numeric" value={patient.age}
              onChange={(e) => setPatient({ ...patient, age: e.target.value })} />}
          </Field>
        </fieldset>

        <fieldset aria-describedby={errors.tests || clashes.length ? 'tests-error' : undefined}
          data-invalid={errors.tests ? 'true' : undefined}>
          <legend>{T.testsTitle}</legend>
          <StateView result={catalogue}>
            {() => (
              <>
                <Field label={T.findTest}>
                  {(p) => <input {...p} type="search" value={testFilter} onChange={(e) => setTestFilter(e.target.value)} />}
                </Field>
                <p aria-live="polite">{T.chosenTests(tests.length)}</p>
                <ul className="test-choices">
                  {shownTests.map((t) => (
                    <li key={t.code}>
                      <label><input type="checkbox" checked={tests.includes(t.code)} onChange={() => toggleTest(t.code)} />
                        {' '}{t.name} <span className="mono small">{t.code}</span></label>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </StateView>
          <div id="tests-error">
            {errors.tests ? <p className="field-error"><Icon name="alert" /> {errors.tests}</p> : null}
            {clashes.map((c) => <p key={c} role="alert" className="field-error"><Icon name="alert" /> {c}</p>)}
          </div>
        </fieldset>

        <fieldset className="inline">
          <legend>{T.urgencyTitle}</legend>
          {URGENCIES.map((u) => (
            <label key={u}><input type="radio" name="urgency" checked={urgency === u} onChange={() => setUrgency(u)} />{' '}
              <Badge text={URGENCY_TEXT[u]} /></label>
          ))}
        </fieldset>

        <fieldset>
          <legend>{T.detailsTitle}</legend>
          <Field label={T.fasting}>
            {(p) => (
              <select {...p} value={fasting} onChange={(e) => setFasting(e.target.value as TriState | '')}>
                <option value="">{T.notSaid}</option>
                {(Object.keys(T.triState) as TriState[]).map((v) => <option key={v} value={v}>{T.triState[v]}</option>)}
              </select>
            )}
          </Field>
          {sex === 'FEMALE' ? (
            <>
              <Field label={T.pregnancy}>
                {(p) => (
                  <select {...p} value={pregnancy} onChange={(e) => setPregnancy(e.target.value as Pregnancy | '')}>
                    <option value="">{T.notSaid}</option>
                    {(Object.keys(T.pregnancies) as Pregnancy[]).map((v) => <option key={v} value={v}>{T.pregnancies[v]}</option>)}
                  </select>
                )}
              </Field>
              <Field label={T.lmp} error={errors.lmp}>
                {(p) => <input {...p} type="date" max={today} value={lmp} onChange={(e) => setLmp(e.target.value)} />}
              </Field>
            </>
          ) : null}
          <Field label={T.note} hint={T.noteHint} error={errors.note}>
            {(p) => <textarea {...p} rows={3} value={note} onChange={(e) => setNote(e.target.value)} />}
          </Field>
        </fieldset>

        <fieldset data-invalid={errors.mode ? 'true' : undefined}>
          <legend>{T.choiceTitle}</legend>
          {MODES.map((m) => (
            <label key={m} className="block"><input type="radio" name="mode" checked={mode === m}
              onChange={() => { setMode(m); setAgreed(false); if (m === 'ASK_PATIENT') setLab(null); }} /> {T.modes[m]}</label>
          ))}
          {errors.mode ? <p className="field-error"><Icon name="alert" /> {errors.mode}</p> : null}
          {mode && mode !== 'ASK_PATIENT' ? (
            <>
              <LabPicker tests={tests} doctorId={picksDoctor && doctorId ? doctorId : undefined} showDoctorMarks
                value={lab?.id ?? null} onChange={(id, name) => setLab(id && name ? { id, name } : null)} />
              {lab ? <p aria-live="polite"><strong>{T.chosenLab(lab.name)}</strong></p> : null}
              {errors.lab ? <p className="field-error"><Icon name="alert" /> {errors.lab}</p> : null}
            </>
          ) : null}
          {mode === 'DOCTOR_PRESELECTED' ? (
            <label className="block"><input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />{' '}
              {T.agreed}</label>
          ) : null}
        </fieldset>

        {blocked ? <NotSendable reasons={blocked.reasons} fallback={blocked.message} /> : null}
        {reviewing ? null : <ErrorNotice error={write.error} />}
        {failedReview ? <p className="field-error" role="alert"><Icon name="alert" /> {T.errorsAbove}</p> : null}
        <button type="submit" className="primary" disabled={write.busy || clashes.length > 0}>{T.review}</button>
        {guard}
      </form>
      <ConfirmDialog open={reviewing !== null} title={T.reviewTitle} confirmLabel={write.busy ? T.placing : T.place}
        cancelLabel={T.reviewBack} busy={write.busy} onConfirm={place} onCancel={() => setReviewing(null)}
        error={write.error}>
        {reviewing ? (
          <>
            {lost.warning ? (
              <div role="alert" className="notice tone-warning"><Icon name="alert" />
                <p>{T.lostOrder} <Link to="/orders">{T.lostOrderLink}</Link></p></div>
            ) : null}
            <p className="notice tone-warning"><Icon name="alert" /> <strong>{T.reviewPhoneCheck(groupedMobile(reviewing.phone))}</strong></p>
            <dl className="facts" data-testid="order-review">
              <dt>{T.reviewPatient}</dt><dd dir="auto">{patient.full_name.trim()}</dd>
              <dt>{T.reviewPhone}</dt><dd className="mono">{groupedMobile(reviewing.phone)}</dd>
              <dt>{T.reviewAgeSex}</dt>
              <dd>{patient.birth_date.trim() ? T.reviewBorn(formatDateOnly(patient.birth_date.trim()))
                : T.reviewYears(Number(patient.age))}, {sex ? T.sexes[sex] : ''}</dd>
              <dt>{T.reviewTests}</dt>
              <dd><ul className="plain-list">{tests.map((c) => <li key={c} dir="auto">{byCode.get(c)?.name ?? c}</li>)}</ul></dd>
              <dt>{T.reviewUrgency}</dt><dd><Badge text={URGENCY_TEXT[urgency]} /></dd>
              <dt>{T.reviewDoctor}</dt><dd dir="auto">{reviewDoctor}</dd>
              <dt>{T.reviewLab}</dt>
              <dd>{mode ? T.modes[mode] : ''}{lab && mode !== 'ASK_PATIENT' ? <><br /><strong dir="auto">{lab.name}</strong></>
                : mode === 'ASK_PATIENT' ? <><br />{T.reviewNoLab}</> : null}</dd>
            </dl>
          </>
        ) : null}
      </ConfirmDialog>
    </PageFrame>
  );
}
