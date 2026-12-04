/**
 * The lab's changes to what it reported (plan WEB A17; backend/app/results/router_lab.py):
 * - correct a CURRENT report: a new PDF, a reason from the list (CorrectionReason), an optional note (never reaches the
 *   patient), the critical tick — POST …/reports/{rid}/correction with one Idempotency-Key per intent;
 * - withdraw a CURRENT report entered in error: each reason explained BEFORE choosing (WRONG_PATIENT / WRONG_ORDER take
 *   the whole correction chain, the others only this version — service.withdraw_report); POST …/withdraw;
 * - a pending test not performed, with a reason and a note — offered for every pending test, also when nothing is
 *   reported yet (ruling O-1); POST …/tests/{code}/not-performed.
 * Refusals: 409 REPEATED_BY_CURRENT_REPORT names the report to change first (shown as sent); 429 TOO_MANY_CHANGES in
 * our words; 409 ORDER_STATE_CONFLICT re-reads the order. Each shown inside its dialog (Y-7).
 * Web review r3: the correction's typing is kept by the page (AA-5: leaving asks first; UX3-12: a refusal because the
 * report changed meanwhile keeps it, says so and offers the newer version); a pre-filled flag clears when its value
 * changes, the range questions and the critical refusal are the report form's (AA-2); sending confirms the patient, the
 * order and the version replaced (AA-4); the critical hint is worded for a no-doctor order (UX3-11).
 */
import { useRef, useState, type FormEvent } from 'react';
import { formatOrderCode } from '../../format/codes';
import { api } from '../../api/client';
import type { ApiError } from '../../api/errors';
import { apiPath } from '../../api/path';
import type { CorrectionReason, NotPerformedReason, Schemas, WithdrawalReason } from '../../api/types';
import { LT } from '../../text/lab';
import { CORRECTION_REASON_TEXT, NOT_PERFORMED_REASON_TEXT } from '../../text/reasons';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { Icon } from '../../ui/Icon';
import { useIntentKey } from '../../ui/intent';
import { asApiError, useWrite } from '../../ui/useWrite';
import { PdfUpload } from './PdfUpload';
import { StructuredFields, structuredBody, structuredProblems, valueTestsFor, ValueQuestions, type ReportDraft } from './ReportForm';
import { checkValue, criticalFlagged, toValueIn, valueQuestions, ValuesEditor, type ValueDraft, type ValueQuestion } from './ValuesEditor';

const A = LT.actions;
const CORRECTION_REASONS = Object.keys(CORRECTION_REASON_TEXT) as CorrectionReason[];
const WITHDRAWAL_REASONS = Object.keys(A.withdrawReasons) as WithdrawalReason[];
const NOT_PERFORMED_REASONS = Object.keys(NOT_PERFORMED_REASON_TEXT) as NotPerformedReason[];
const NOTE_MAX = 500;

/** A refused change in words: some codes are ours, the rest (incl. REPEATED_BY_CURRENT_REPORT) as the server sent. */
export function changeError(e: unknown, onConflict: () => void): string | ApiError {
  const err = asApiError(e);
  if (err.code === 'TOO_MANY_CHANGES') return A.tooManyChanges;
  if (err.code === 'ORDER_STATE_CONFLICT') { onConflict(); return A.changedSince; }
  return err;
}

function Note({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <Field label={A.note} hint={A.noteHint}>
      {(p) => <textarea {...p} rows={2} maxLength={NOTE_MAX} value={value} onChange={(e) => onChange(e.target.value)} />}
    </Field>
  );
}

/** A report's values back as editable rows (Z-6: a correction starts from the values it replaces) — each keeping the
 *  flag it was pre-filled with only while its value is unchanged (AA-2 (a)). */
export function draftsOf(values: ReadonlyArray<Schemas['ValueOut']>): ValueDraft[] {
  return values.map((v) => ({
    test_code: v.test_code, analyte: v.analyte ?? '', kind: v.value_text !== null && v.value_quantity === null ? 'written' : 'number',
    comparator: (v.comparator ?? '') as ValueDraft['comparator'], quantity: v.value_quantity ?? '', text: v.value_text ?? '',
    unit: v.unit ?? '', low: v.reference_low ?? '', high: v.reference_high ?? '', rangeText: v.reference_text ?? '',
    flag: v.flag ?? '', comment: v.comment ?? '', prefilledFlag: v.flag ?? '',
  }));
}

type Structured = Pick<ReportDraft, 'interpreterName' | 'interpreterReg' | 'interpreterHpr' | 'conclusion'>;

/**
 * What the lab person typed for one correction — kept by the PAGE above every re-read (web review r3, AA-5 / UX3-6:
 * leaving with it asks first; UX3-12: a refusal because the report changed meanwhile keeps it and says so).
 */
export interface CorrectionDraft {
  file: Schemas['FileUploaded'] | null; fileName: string | null; reason: CorrectionReason | ''; note: string;
  /** Z-6: a yes/no with NO default. */
  critical: boolean | null;
  values: ValueDraft[]; structured: Structured; askedStructured: boolean;
  /** Something in the values or the pathologist fields was edited. */
  touched: boolean;
  /** UX3-12: the refusal said when the report changed meanwhile (kept through the re-read). */
  refusal: string | null;
}

export function newCorrection(report: Schemas['ReportOut']): CorrectionDraft {
  return { file: null, fileName: null, reason: '', note: '', critical: null, values: draftsOf(report.values),
    structured: { interpreterName: report.interpreter?.name ?? '', interpreterReg: report.interpreter?.registration_number ?? '',
      interpreterHpr: report.interpreter?.hpr_id ?? '', conclusion: report.conclusion ?? '' },
    askedStructured: false, touched: false, refusal: null };
}

/** True once anything was chosen, typed or uploaded for the correction. */
export function correctionDirty(d: CorrectionDraft): boolean {
  return d.file !== null || d.reason !== '' || d.note.trim() !== '' || d.critical !== null || d.touched;
}

/** The order facts a correction confirms against (AA-4) and words its hint by (UX3-11). */
export interface CorrectionTarget { patientName: string; shortRef: string; noDoctor: boolean }

/** The page's store of open corrections, per report id. */
export interface Corrections {
  drafts: Record<string, CorrectionDraft>;
  open(reportId: string, draft: CorrectionDraft): void;
  patch(reportId: string, patch: Partial<CorrectionDraft>): void;
  close(reportId: string): void;
}

/** Report codes that say the corrected version is no longer the one in force (UX3-12). */
const NOT_CURRENT = new Set(['REPORT_NOT_CURRENT', 'REPORT_WITHDRAWN']);

function Correction({ orderId, report, draft, onDraft, onDone, onClose, catalogue, hfr, testNames, target }: {
  orderId: string; report: Schemas['ReportOut']; draft: CorrectionDraft; onDraft: (patch: Partial<CorrectionDraft>) => void;
  onDone: () => void; onClose: () => void;
  catalogue: ReadonlyArray<Schemas['CatalogueTestOut']>; hfr: boolean; testNames: Record<string, string>;
  target: CorrectionTarget;
}) {
  const [valueErrors, setValueErrors] = useState<Array<Record<string, string>>>([]);
  const nameRef = useRef<HTMLInputElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [questions, setQuestions] = useState<ValueQuestion[] | null>(null);
  const [confirming, setConfirming] = useState(false);
  const intent = useIntentKey();
  const write = useWrite();
  const known = new Map(catalogue.map((t) => [t.code, t]));
  // The report's tests and their parts, plus every code a prefilled value already carries (never a hidden code).
  const valueTests = valueTestsFor([...report.tests, ...report.values.map((v) => v.test_code)], testNames, known);
  const { file, reason, critical, values, structured } = draft;

  function submit(e: FormEvent) {
    e.preventDefault();
    const found: Record<string, string> = {};
    if (!file) found.file = LT.upload.needFile;
    if (!reason) found.reason = A.noReason;
    if (critical === null) found.critical = A.criticalNeeded;
    // AA-2 (c), API3-1: "No critical result" with a critical flag would be overridden by the API (it counts flags).
    const flagged = critical === false ? criticalFlagged(values, valueTests) : null;
    if (flagged) found.critical = A.criticalFlaggedNo(flagged.name, flagged.flag);
    const perValue = values.map(checkValue);
    if (perValue.some((v) => Object.keys(v).length > 0)) found.values = LT.report.errors.fixValues;
    Object.assign(found, structuredProblems(structured));
    setProblems(found);
    setValueErrors(perValue);
    onDraft({ refusal: null });
    if (!file || !reason || critical === null || Object.keys(found).length > 0) return;
    // AA-2 (b): the same questions as the report form, before the target is confirmed.
    const asked = valueQuestions(values, valueTests);
    if (asked.length > 0) { setQuestions(asked); return; }
    write.setError(null);
    setConfirming(true);
  }

  function send() {
    if (!file || !reason || critical === null) return;
    const body: Schemas['CorrectionIn'] = { file_id: file.file_id, reason, critical, values: values.map(toValueIn),
      ...(draft.note.trim() ? { note: draft.note.trim() } : {}), ...structuredBody(structured) };
    void write.run(async () => {
      try {
        await intent.run(body, (idempotencyKey) => api('POST',
          apiPath`/api/v1/lab/orders/${orderId}/reports/${report.id}/correction`, { body, idempotencyKey }));
      } catch (err) {
        const refused = asApiError(err);
        if (refused.code === 'INTERPRETER_REQUIRED') {
          setConfirming(false);
          onDraft({ askedStructured: true });
          setProblems({ interpreter: refused.message });
          setTimeout(() => nameRef.current?.focus(), 0);
          return;
        }
        if (NOT_CURRENT.has(refused.code)) {
          // UX3-12: kept (with the API's words) by the page; the re-read shows the newer version to correct.
          setConfirming(false);
          onDraft({ refusal: refused.message });
          onDone();
          return;
        }
        const said = changeError(refused, onDone);
        if (typeof said === 'string') { setConfirming(false); onDraft({ refusal: said }); return; }
        throw said;
      }
      setConfirming(false);
      onDone();
      onClose();
    });
  }

  const names = report.tests.map((t) => testNames[t] ?? t).join(', ');
  return (
    <>
    <form ref={formRef} noValidate onSubmit={submit} onKeyDown={noImplicitSubmit} className="op-box" aria-label={A.correctTitle(report.version)}>
      <h4>{A.correctTitle(report.version)}</h4>
      <p className="hint">{A.correctExplain}</p>
      <PdfUpload orderId={orderId} uploaded={file} uploadedName={draft.fileName}
        onUploaded={(f, fileName) => onDraft({ file: f, fileName: f ? fileName : null })} />
      {problems.file ? <p className="field-error"><Icon name="alert" /> {problems.file}</p> : null}
      <Field label={A.reason} required error={problems.reason}>
        {(p) => (
          <select {...p} value={reason} onChange={(e) => onDraft({ reason: e.target.value as CorrectionReason })}>
            <option value="">{A.chooseReason}</option>
            {CORRECTION_REASONS.map((r) => <option key={r} value={r}>{CORRECTION_REASON_TEXT[r]}</option>)}
          </select>
        )}
      </Field>
      <Note value={draft.note} onChange={(note) => onDraft({ note })} />
      {report.values.length > 0 ? <p className="hint">{A.valuesFromEarlier(report.version)}</p> : null}
      <ValuesEditor value={values} onChange={(next) => onDraft({ values: next, touched: true })} tests={valueTests}
        errors={valueErrors} />
      {problems.values ? <p className="field-error"><Icon name="alert" /> {problems.values}</p> : null}
      <fieldset className={problems.critical ? 'field has-error' : 'field'}>
        <legend>{A.criticalQuestion}</legend>
        {report.critical || report.critical_ticked ? <p><strong>{A.earlierWasCritical(report.version)}</strong></p> : null}
        <p className="hint">{target.noDoctor ? A.criticalHintNoDoctor : A.criticalHint}</p>
        <label className="block"><input type="radio" name={`critical-${report.id}`} checked={critical === true}
          onChange={() => onDraft({ critical: true })} /> {A.criticalYes}</label>
        <label className="block"><input type="radio" name={`critical-${report.id}`} checked={critical === false}
          onChange={() => onDraft({ critical: false })} /> {A.criticalNo}</label>
        {problems.critical ? <p className="field-error"><Icon name="alert" /> {problems.critical}</p> : null}
      </fieldset>
      {hfr || draft.askedStructured ? <StructuredFields value={structured} problems={problems} nameRef={nameRef}
        onChange={(patch: Partial<ReportDraft>) => onDraft({ structured: { ...structured, ...patch }, touched: true })} /> : null}
      {draft.refusal ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{draft.refusal}</p></div> : null}
      {confirming ? null : <ErrorNotice error={write.error} />}
      <div className="toolbar">
        <button type="submit" className="primary" disabled={write.busy}>{A.sendCorrection}</button>
        <button type="button" onClick={onClose}>{A.cancel}</button>
      </div>
    </form>
    <ValueQuestions questions={questions} busy={write.busy} formRef={formRef}
      onSend={() => { setQuestions(null); write.setError(null); setConfirming(true); }} onBack={() => setQuestions(null)} />
    <ConfirmDialog open={confirming} title={A.confirmTitle(target.patientName, formatOrderCode(target.shortRef), report.version)}
      confirmLabel={A.confirmSend} busy={write.busy} onConfirm={send} onCancel={() => setConfirming(false)}
      error={write.error}>
      <p>{A.confirmTests(names)}</p>
      {draft.fileName ? <p>{A.confirmFile(draft.fileName)}</p> : null}
      {reason ? <p>{A.reason} {CORRECTION_REASON_TEXT[reason]}</p> : null}
    </ConfirmDialog>
    </>
  );
}

/** Correct or withdraw one CURRENT report of this lab. The open correction is kept by the page (`corrections`). */
export function ReportActions({ orderId, report, onChanged, catalogue = [], hfr = false, testNames = {}, corrections,
  target }: {
  orderId: string; report: Schemas['ReportOut']; onChanged: () => void;
  catalogue?: ReadonlyArray<Schemas['CatalogueTestOut']>; hfr?: boolean; testNames?: Record<string, string>;
  corrections: Corrections; target: CorrectionTarget;
}) {
  const [withdrawing, setWithdrawing] = useState(false);
  const [reason, setReason] = useState<WithdrawalReason | ''>('');
  const [note, setNote] = useState('');
  const [error, setError] = useState<string | ApiError | null>(null);
  const write = useWrite();
  const draft = corrections.drafts[report.id];
  function withdraw() {
    if (!reason) { setError(A.noReason); return; }
    setError(null);
    const body = { reason, ...(note.trim() ? { note: note.trim() } : {}) };
    void write.run(async () => {
      try {
        await api('POST', apiPath`/api/v1/lab/orders/${orderId}/reports/${report.id}/withdraw`, { body });
      } catch (err) {
        const said = changeError(err, onChanged);
        setError(said);
        return;
      }
      setWithdrawing(false);
      onChanged();
    });
  }
  if (report.status !== 'CURRENT') return null;
  return (
    <div className="row-actions">
      {draft ? <Correction orderId={orderId} report={report} draft={draft} onDraft={(patch) => corrections.patch(report.id, patch)}
        onDone={onChanged} onClose={() => corrections.close(report.id)} catalogue={catalogue} hfr={hfr} testNames={testNames}
        target={target} /> : (
        <button type="button" onClick={() => corrections.open(report.id, newCorrection(report))}>{A.correct(report.version)}</button>
      )}{' '}
      <button type="button" onClick={() => { setError(null); setReason(''); setNote(''); setWithdrawing(true); }}>
        {A.withdraw(report.version)}
      </button>
      <ConfirmDialog open={withdrawing} danger title={A.withdrawTitle(report.version)} confirmLabel={A.withdrawConfirm}
        busy={write.busy} onConfirm={withdraw} onCancel={() => setWithdrawing(false)} error={error}
        confirmDisabled={!reason}>
        <fieldset>
          <legend>{A.withdrawIntro}</legend>
          {WITHDRAWAL_REASONS.map((r) => (
            <label key={r} className="block">
              <input type="radio" name={`withdraw-${report.id}`} value={r} checked={reason === r}
                onChange={() => setReason(r)} /> {A.withdrawReasons[r]}
            </label>
          ))}
        </fieldset>
        <Note value={note} onChange={setNote} />
        <p className="hint">{A.withdrawAbha}</p>
      </ConfirmDialog>
    </div>
  );
}

/**
 * UX3-12: a correction kept by the page whose report is no longer CURRENT (corrected or withdrawn by someone else
 * meanwhile). Its typing is kept; the person moves it onto the version in force now, or discards it.
 */
export function StaleCorrections({ reports, corrections, ownLabId }: {
  reports: ReadonlyArray<Schemas['ReportOut']>; corrections: Corrections; ownLabId: string;
}) {
  const stale = Object.entries(corrections.drafts).flatMap(([id, draft]) => {
    const was = reports.find((r) => r.id === id);
    if (was && was.status === 'CURRENT') return [];
    let now = was;
    const seen = new Set<string>();
    while (now && now.status === 'SUPERSEDED' && now.superseded_by_report_id && !seen.has(now.id)) {
      seen.add(now.id);
      now = reports.find((r) => r.id === now?.superseded_by_report_id);
    }
    // After a withdrawal the earlier version may be in force again: this lab's CURRENT report sharing a test.
    const newer = now && now.status === 'CURRENT' ? now
      : reports.find((r) => r.status === 'CURRENT' && r.lab.id === ownLabId && was?.tests.some((t) => r.tests.includes(t)));
    return [{ id, draft, was, newer }];
  });
  if (stale.length === 0) return null;
  return (
    <>
      {stale.map(({ id, draft, was, newer }) => {
        const v = was?.version ?? 0;
        const why = !was ? A.staleGone : was.status === 'WITHDRAWN' ? A.staleWithdrawn
          : newer ? A.staleReplaced(newer.version) : A.staleGone;
        return (
          <section key={id} role="alert" className="notice tone-warning" aria-label={A.staleTitle(v)}>
            <Icon name="alert" />
            <div>
              <p><strong>{A.staleTitle(v)}</strong></p>
              <p>{A.staleBody(v, why)}</p>
              {draft.refusal ? <p className="muted">{draft.refusal}</p> : null}
              <div className="toolbar">
                {newer && !corrections.drafts[newer.id] ? (
                  <button type="button" className="primary" onClick={() => {
                    corrections.open(newer.id, { ...draft, refusal: null });
                    corrections.close(id);
                  }}>{A.staleMove(newer.version)}</button>
                ) : null}
                <button type="button" onClick={() => corrections.close(id)}>{A.staleDiscard}</button>
              </div>
            </div>
          </section>
        );
      })}
    </>
  );
}

/** Every pending test, each with "not performed" — also when nothing is reported yet (ruling O-1). */
export function PendingTests({ orderId, pending, testNames, onChanged }: {
  orderId: string; pending: string[]; testNames: Record<string, string>; onChanged: () => void;
}) {
  const [asking, setAsking] = useState<string | null>(null);
  const [reason, setReason] = useState<NotPerformedReason | ''>('');
  const [note, setNote] = useState('');
  const [error, setError] = useState<string | ApiError | null>(null);
  const write = useWrite();
  if (pending.length === 0) return null;
  const nameOf = (code: string) => testNames[code] ?? code;
  function confirm() {
    const code = asking;
    if (!code || !reason) { setError(A.noReason); return; }
    const body = { reason, ...(note.trim() ? { note: note.trim() } : {}) };
    void write.run(async () => {
      try {
        await api('POST', apiPath`/api/v1/lab/orders/${orderId}/tests/${code}/not-performed`, { body });
      } catch (err) {
        const said = changeError(err, onChanged);
        setError(said);
        return;
      }
      setAsking(null);
      onChanged();
    });
  }
  return (
    <section aria-labelledby="pending-tests">
      <h3 id="pending-tests">{A.pendingTitle}</h3>
      <ul className="plain-list">
        {pending.map((code) => (
          <li key={code}>
            <span dir="auto">{nameOf(code)}</span> <span className="mono code">{code}</span>{' '}
            <button type="button" onClick={() => { setError(null); setReason(''); setNote(''); setAsking(code); }}>
              {A.notPerformed(nameOf(code))}
            </button>
          </li>
        ))}
      </ul>
      <ConfirmDialog open={asking !== null} title={A.notPerformedTitle(asking ? nameOf(asking) : '')}
        confirmLabel={A.notPerformedConfirm} busy={write.busy} onConfirm={confirm} onCancel={() => setAsking(null)}
        error={error} confirmDisabled={!reason}>
        <p>{A.notPerformedExplain}</p>
        <p>{A.notPerformedLater}</p>
        <fieldset>
          <legend>{A.notPerformedReason}</legend>
          {NOT_PERFORMED_REASONS.map((r) => (
            <label key={r} className="block">
              <input type="radio" name="not-performed" value={r} checked={reason === r} onChange={() => setReason(r)} />{' '}
              {NOT_PERFORMED_REASON_TEXT[r]}
            </label>
          ))}
        </fieldset>
        <Note value={note} onChange={setNote} />
      </ConfirmDialog>
    </section>
  );
}
