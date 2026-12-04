/**
 * The lab sends a report (plan WEB A16): the raw PDF is uploaded first (PdfUpload — POST …/report-files), then
 * attached with POST /api/v1/lab/orders/{id}/reports {file_id, tests, values, critical, comment} with ONE
 * Idempotency-Key per intent (a double click or a retry after a lost answer attaches one report).
 * Before the attach, positive identification (W-7): "This report is for <name>, <age/sex>, order <ABCD-EFGH>. I confirm
 * it is this patient's report." — nothing is sent until it is ticked. Reported and still-waiting tests by name; the
 * report may cover some or all of the PENDING tests, and tests marked NOT PERFORMED (a report clears the mark — ruling
 * D-4, web review r2 Z-12). The comment reaches the doctor, never the patient; written values (≤ 40) and written ranges
 * (≤ 60) reach the patient and say so. A suspended lab still reports orders it accepted (R-01) — the page never hides
 * the form for it. Refusals (VALUE_DIFFERS naming the test, CORRECTION_REQUIRED, …) are shown as sent; 409
 * ORDER_STATE_CONFLICT re-reads the order.
 * Web review r2:
 * - Z-3: the draft lives ABOVE the order's read (LabOrder, keyed by order id) and is cleared only after a send.
 * - Z-4: Enter in a one-line field never sends (only the button does).
 * - Z-1: a typed number outside the typed numeric range with NO flag is a question before sending — never a flag
 *   derived here.
 * - Z-7: with an HFR id (or after 422 INTERPRETER_REQUIRED) the signing pathologist and the conclusion.
 * - Z-14: replacing the PDF clears the identity tick; unticking a test clears the test of its values.
 */
import { useRef, useState, type FormEvent, type Ref } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { formatOrderCode } from '../../format/codes';
import { LT } from '../../text/lab';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { Icon } from '../../ui/Icon';
import { useIntentKey } from '../../ui/intent';
import { asApiError, useWrite } from '../../ui/useWrite';
import { PdfUpload } from './PdfUpload';
import { checkValue, outsideTypedRange, toValueIn, ValuesEditor, type ValueDraft } from './ValuesEditor';

const T = LT.report;
const HPR = /^\d{14}$/;

/** What the lab person typed for one order's report — kept by the page above every re-read (Z-3). */
export interface ReportDraft {
  file: Schemas['FileUploaded'] | null; fileName: string | null; tests: string[]; values: ValueDraft[];
  critical: boolean; comment: string; confirmed: boolean;
  interpreterName: string; interpreterReg: string; interpreterHpr: string; conclusion: string;
}

export function emptyDraft(): ReportDraft {
  return { file: null, fileName: null, tests: [], values: [], critical: false, comment: '', confirmed: false,
    interpreterName: '', interpreterReg: '', interpreterHpr: '', conclusion: '' };
}

/** True once anything was typed, chosen or uploaded. */
export function isDirty(d: ReportDraft): boolean {
  return d.file !== null || d.tests.length > 0 || d.values.length > 0 || d.critical || d.comment.trim() !== ''
    || d.interpreterName.trim() !== '' || d.interpreterReg.trim() !== '' || d.conclusion.trim() !== '';
}

/** The codes a value may be for: each chosen test and the components of a chosen panel, with their names. */
export function valueTestsFor(tests: string[], names: Record<string, string>,
  known: ReadonlyMap<string, Schemas['CatalogueTestOut']>): Array<{ code: string; name: string }> {
  const out: Array<{ code: string; name: string }> = [];
  const offered = new Set<string>();
  const offer = (code: string, name: string) => { if (!offered.has(code)) { offered.add(code); out.push({ code, name }); } };
  for (const code of tests) {
    offer(code, names[code] ?? known.get(code)?.name ?? code);
    for (const part of known.get(code)?.components ?? []) offer(part, known.get(part)?.name ?? part);
  }
  return out;
}

/** A value whose test is no longer offered keeps no hidden test code (UX2-11: the select would say "Choose a test"). */
export function dropUnofferedTests(values: ValueDraft[], offered: Array<{ code: string }>): ValueDraft[] {
  const codes = new Set(offered.map((t) => t.code));
  return values.map((v) => (v.test_code && !codes.has(v.test_code) ? { ...v, test_code: '' } : v));
}

/** The pathologist and the conclusion as the API takes them (both optional; the name and number go together). */
export function structuredBody(d: Pick<ReportDraft, 'interpreterName' | 'interpreterReg' | 'interpreterHpr' | 'conclusion'>):
  Pick<Schemas['ReportIn'], 'interpreter' | 'conclusion'> {
  const out: Pick<Schemas['ReportIn'], 'interpreter' | 'conclusion'> = {};
  if (d.interpreterName.trim() || d.interpreterReg.trim()) {
    out.interpreter = { name: d.interpreterName.trim(), registration_number: d.interpreterReg.trim(),
      ...(d.interpreterHpr.trim() ? { hpr_id: d.interpreterHpr.trim() } : {}) };
  }
  if (d.conclusion.trim()) out.conclusion = d.conclusion.trim();
  return out;
}

export function structuredProblems(d: ReportDraft | Pick<ReportDraft, 'interpreterName' | 'interpreterReg'
  | 'interpreterHpr' | 'conclusion'>): Record<string, string> {
  const found: Record<string, string> = {};
  if (Boolean(d.interpreterName.trim()) !== Boolean(d.interpreterReg.trim())) found.interpreter = T.interpreterBoth;
  if (d.interpreterHpr.trim() && !HPR.test(d.interpreterHpr.trim())) found.hpr = T.hprShape;
  if (d.conclusion.trim().length > 300) found.conclusion = T.errors.conclusion;
  return found;
}

/** The pathologist and conclusion fields (report and correction forms). */
export function StructuredFields({ value, onChange, problems, nameRef }: {
  value: Pick<ReportDraft, 'interpreterName' | 'interpreterReg' | 'interpreterHpr' | 'conclusion'>;
  onChange: (patch: Partial<ReportDraft>) => void; problems: Record<string, string>;
  nameRef?: Ref<HTMLInputElement>;
}) {
  return (
    <fieldset className="field">
      <legend>{T.structuredTitle}</legend>
      <p className="hint">{T.structuredHint}</p>
      <Field label={T.interpreterName} error={problems.interpreter}>
        {(p) => <input {...p} ref={nameRef} maxLength={120} value={value.interpreterName}
          onChange={(e) => onChange({ interpreterName: e.target.value })} />}
      </Field>
      <Field label={T.interpreterReg}>
        {(p) => <input {...p} maxLength={40} value={value.interpreterReg}
          onChange={(e) => onChange({ interpreterReg: e.target.value })} />}
      </Field>
      <Field label={T.interpreterHpr} error={problems.hpr}>
        {(p) => <input {...p} className="mono" inputMode="numeric" maxLength={14} value={value.interpreterHpr}
          onChange={(e) => onChange({ interpreterHpr: e.target.value })} />}
      </Field>
      <Field label={T.conclusion} hint={T.conclusionHint} error={problems.conclusion}>
        {(p) => <textarea {...p} rows={2} maxLength={300} value={value.conclusion}
          onChange={(e) => onChange({ conclusion: e.target.value })} />}
      </Field>
    </fieldset>
  );
}

export function ReportForm({ order, ageSex, catalogue, hfr, draft, onDraft, onSent, onConflict }: {
  order: Schemas['LabOrderOut']; ageSex: string;
  catalogue: ReadonlyArray<Schemas['CatalogueTestOut']>;
  /** The lab has an HFR id: the pathologist and conclusion fields are shown from the start. */
  hfr: boolean;
  draft: ReportDraft; onDraft: (patch: Partial<ReportDraft> | ((d: ReportDraft) => Partial<ReportDraft>)) => void;
  onSent: (report: Schemas['ReportOut']) => void; onConflict: () => void;
}) {
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [valueErrors, setValueErrors] = useState<Array<Record<string, string>>>([]);
  const [askedStructured, setAskedStructured] = useState(false);
  const [outside, setOutside] = useState<string[] | null>(null);
  const [conflict, setConflict] = useState(false);
  const nameRef = useRef<HTMLInputElement>(null);
  const intent = useIntentKey();
  const write = useWrite();

  const names: Record<string, string> = Object.fromEntries(order.tests.map((t) => [t.code, t.name]));
  const known = new Map(catalogue.map((t) => [t.code, t]));
  const notPerformed = order.tests_not_performed.map((n) => n.code).filter((c) => !order.tests_pending.includes(c));
  const valueTests = valueTestsFor(draft.tests, names, known);
  const showStructured = hfr || askedStructured;

  function setTests(tests: string[]) {
    onDraft((d) => ({ tests, values: dropUnofferedTests(d.values, valueTestsFor(tests, names, known)) }));
  }

  function send() {
    if (!draft.file) return;
    const body: Schemas['ReportIn'] = { file_id: draft.file.file_id, tests: draft.tests,
      values: draft.values.map(toValueIn), critical: draft.critical,
      ...(draft.comment.trim() ? { comment: draft.comment.trim() } : {}), ...structuredBody(draft) };
    setConflict(false);
    void write.run(async () => {
      let out: Schemas['ReportOut'];
      try {
        out = await intent.run(body, (idempotencyKey) => api<Schemas['ReportOut']>('POST',
          apiPath`/api/v1/lab/orders/${order.id}/reports`, { body, idempotencyKey }));
      } catch (err) {
        const refused = asApiError(err);
        if (refused.code === 'ORDER_STATE_CONFLICT') { setConflict(true); onConflict(); return; }
        if (refused.code === 'INTERPRETER_REQUIRED') {
          setAskedStructured(true);
          setProblems({ interpreter: refused.message });
          setTimeout(() => nameRef.current?.focus(), 0);
          return;
        }
        throw refused;
      }
      onSent(out);
    });
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const found: Record<string, string> = {};
    if (!draft.file) found.file = LT.upload.needFile;
    if (draft.tests.length === 0) found.tests = T.needTests;
    if (draft.comment.length > 1000) found.comment = T.errors.reportComment;
    const perValue = draft.values.map(checkValue);
    if (perValue.some((v) => Object.keys(v).length > 0)) found.values = T.errors.fixValues;
    if (!draft.confirmed) found.confirm = T.needConfirm;
    Object.assign(found, structuredProblems(draft));
    setProblems(found);
    setValueErrors(perValue);
    if (Object.keys(found).length > 0 || !draft.file) return;
    const sentences = draft.values.flatMap((v) => {
      const side = outsideTypedRange(v);
      if (!side) return [];
      const name = valueTests.find((t) => t.code === v.test_code)?.name ?? v.test_code;
      return [T.outside(v.analyte.trim() ? `${name} — ${v.analyte.trim()}` : name, v.quantity.trim(), side.side, side.range)];
    });
    if (sentences.length > 0) { setOutside(sentences); return; }
    send();
  }

  const box = (code: string) => (
    <label key={code} className="block">
      <input type="checkbox" checked={draft.tests.includes(code)}
        onChange={(e) => setTests(e.target.checked ? [...draft.tests, code] : draft.tests.filter((c) => c !== code))} />{' '}
      {names[code] ?? code} <span className="mono code">{code}</span>
    </label>
  );

  return (
    <>
    <form noValidate onSubmit={submit} onKeyDown={noImplicitSubmit} aria-label={T.title}>
      <h2>{T.title}</h2>
      <dl className="facts">
        <dt>{T.reportedSoFar}</dt>
        <dd>{order.tests_reported.length ? order.tests_reported.map((c) => names[c] ?? c).join(', ') : T.nothingYet}</dd>
        <dt>{T.waiting}</dt>
        <dd>{order.tests_pending.length ? order.tests_pending.map((c) => names[c] ?? c).join(', ') : T.nothingYet}</dd>
      </dl>
      <PdfUpload orderId={order.id} uploaded={draft.file} uploadedName={draft.fileName}
        onUploaded={(file, fileName) => onDraft(file ? { file, fileName } : { file: null, fileName: null, confirmed: false })} />
      {problems.file ? <p className="field-error"><Icon name="alert" /> {problems.file}</p> : null}
      <fieldset className={problems.tests ? 'field has-error' : 'field'}>
        <legend>{T.which}</legend>
        <p className="hint">{T.whichHint}</p>
        {order.tests_pending.map(box)}
        {notPerformed.length > 0 ? (
          <>
            <p><strong>{T.notPerformedTests}</strong></p>
            {notPerformed.map(box)}
          </>
        ) : null}
        {problems.tests ? <p className="field-error"><Icon name="alert" /> {problems.tests}</p> : null}
      </fieldset>
      <ValuesEditor value={draft.values} onChange={(values) => onDraft({ values })} tests={valueTests} errors={valueErrors} />
      {problems.values ? <p className="field-error"><Icon name="alert" /> {problems.values}</p> : null}
      <label className="block" htmlFor="report-critical">
        <input id="report-critical" type="checkbox" checked={draft.critical} aria-describedby="report-critical-hint"
          onChange={(e) => onDraft({ critical: e.target.checked })} /> {T.critical}
      </label>
      <p id="report-critical-hint" className="hint">{T.criticalHint}</p>
      <Field label={T.comment} hint={T.commentHint} error={problems.comment}>
        {(p) => <textarea {...p} rows={3} maxLength={1000} value={draft.comment} onChange={(e) => onDraft({ comment: e.target.value })} />}
      </Field>
      {showStructured ? <StructuredFields value={draft} onChange={onDraft} problems={problems} nameRef={nameRef} /> : null}
      <div className={problems.confirm ? 'field has-error' : 'field'}>
        <label className="block">
          <input type="checkbox" checked={draft.confirmed} onChange={(e) => onDraft({ confirmed: e.target.checked })} />{' '}
          <strong>{T.confirm(order.patient.full_name, ageSex, formatOrderCode(order.short_ref))}</strong>
        </label>
        {problems.confirm ? <p className="field-error"><Icon name="alert" /> {problems.confirm}</p> : null}
      </div>
      {conflict ? <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{LT.order.changedSince}</p></div> : null}
      <ErrorNotice error={write.error} />
      <button type="submit" className="primary" disabled={write.busy}>{write.busy ? T.sending : T.send}</button>
    </form>
    <ConfirmDialog open={outside !== null} title={T.outsideTitle} confirmLabel={T.sendWithoutFlag}
        cancelLabel={T.chooseFlag} busy={write.busy} onCancel={() => setOutside(null)}
        onConfirm={() => { setOutside(null); send(); }}>
        {(outside ?? []).map((line) => <p key={line}>{line}</p>)}
        <p className="hint">{T.outsideNote}</p>
      </ConfirmDialog>
    </>
  );
}
