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
 */
import { useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import type { ApiError } from '../../api/errors';
import { apiPath } from '../../api/path';
import type { CorrectionReason, NotPerformedReason, Schemas, WithdrawalReason } from '../../api/types';
import { LT } from '../../text/lab';
import { CORRECTION_REASON_TEXT, NOT_PERFORMED_REASON_TEXT } from '../../text/reasons';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { useIntentKey } from '../../ui/intent';
import { asApiError, useWrite } from '../../ui/useWrite';
import { PdfUpload } from './PdfUpload';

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

function Correction({ orderId, report, onDone, onClose }: {
  orderId: string; report: Schemas['ReportOut']; onDone: () => void; onClose: () => void;
}) {
  const [file, setFile] = useState<Schemas['FileUploaded'] | null>(null);
  const [reason, setReason] = useState<CorrectionReason | ''>('');
  const [note, setNote] = useState('');
  const [critical, setCritical] = useState(false);
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [refusal, setRefusal] = useState<string | null>(null);
  const intent = useIntentKey();
  const write = useWrite();
  function submit(e: FormEvent) {
    e.preventDefault();
    const found: Record<string, string> = {};
    if (!file) found.file = LT.upload.needFile;
    if (!reason) found.reason = A.noReason;
    setProblems(found);
    setRefusal(null);
    if (!file || !reason) return;
    const body = { file_id: file.file_id, reason, critical, ...(note.trim() ? { note: note.trim() } : {}) };
    void write.run(async () => {
      try {
        await intent.run(body, (idempotencyKey) => api('POST',
          apiPath`/api/v1/lab/orders/${orderId}/reports/${report.id}/correction`, { body, idempotencyKey }));
      } catch (err) {
        const said = changeError(err, onDone);
        if (typeof said === 'string') { setRefusal(said); return; }
        throw said;
      }
      onDone();
      onClose();
    });
  }
  return (
    <form noValidate onSubmit={submit} className="op-box" aria-label={A.correctTitle(report.version)}>
      <h4>{A.correctTitle(report.version)}</h4>
      <p className="hint">{A.correctExplain}</p>
      <PdfUpload orderId={orderId} uploaded={file} onUploaded={setFile} />
      {problems.file ? <p className="field-error"><Icon name="alert" /> {problems.file}</p> : null}
      <Field label={A.reason} required error={problems.reason}>
        {(p) => (
          <select {...p} value={reason} onChange={(e) => setReason(e.target.value as CorrectionReason)}>
            <option value="">{A.chooseReason}</option>
            {CORRECTION_REASONS.map((r) => <option key={r} value={r}>{CORRECTION_REASON_TEXT[r]}</option>)}
          </select>
        )}
      </Field>
      <Note value={note} onChange={setNote} />
      <label className="block">
        <input type="checkbox" checked={critical} onChange={(e) => setCritical(e.target.checked)} /> {A.criticalTick}
      </label>
      <p className="hint">{A.criticalHint}</p>
      {refusal ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{refusal}</p></div> : null}
      <ErrorNotice error={write.error} />
      <div className="toolbar">
        <button type="submit" className="primary" disabled={write.busy}>{A.sendCorrection}</button>
        <button type="button" onClick={onClose}>{A.cancel}</button>
      </div>
    </form>
  );
}

/** Correct or withdraw one CURRENT report of this lab. */
export function ReportActions({ orderId, report, onChanged }: {
  orderId: string; report: Schemas['ReportOut']; onChanged: () => void;
}) {
  const [correcting, setCorrecting] = useState(false);
  const [withdrawing, setWithdrawing] = useState(false);
  const [reason, setReason] = useState<WithdrawalReason | ''>('');
  const [note, setNote] = useState('');
  const [error, setError] = useState<string | ApiError | null>(null);
  const write = useWrite();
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
      {correcting ? <Correction orderId={orderId} report={report} onDone={onChanged} onClose={() => setCorrecting(false)} /> : (
        <button type="button" onClick={() => setCorrecting(true)}>{A.correct(report.version)}</button>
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
