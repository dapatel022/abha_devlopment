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
 * Web review r3:
 * - AA-2: a chosen flag that contradicts the typed range is questioned too, each value named by its row (UX3-9: "go
 *   back" focuses that row's flag); a critical flag with the box unticked is refused, naming the value (the API counts
 *   critical flags whatever the tick says).
 * - AA-3 (UX3-4, UX3-13): after every re-read the draft is reconciled with the order (`reconcileDraft`): a test reported
 *   meanwhile leaves it, named, its typed values kept to compare and never sent; the identity tick is cleared when the
 *   set of tests changes. A test without a visible tick is never sent.
 * - UX3-11: the critical hint is worded for a no-doctor (family app) order.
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
import { formatClockIST } from '../../format/time';
import { ResultValue } from '../../ui/ResultValue';
import { checkValue, criticalFlagged, focusFlag, toValueIn, valueQuestions, ValuesEditor, type ValueDraft,
  type ValueQuestion } from './ValuesEditor';

const T = LT.report;
const HPR = /^\d{14}$/;

/** What the lab person typed for one order's report — kept by the page above every re-read (Z-3). */
export interface ReportDraft {
  file: Schemas['FileUploaded'] | null; fileName: string | null; tests: string[]; values: ValueDraft[];
  critical: boolean; comment: string; confirmed: boolean;
  interpreterName: string; interpreterReg: string; interpreterHpr: string; conclusion: string;
  /** AA-3: tests reported meanwhile by someone else — out of the report, their typed values kept to compare only. */
  removed: Array<{ code: string; values: ValueDraft[] }>;
}

export function emptyDraft(): ReportDraft {
  return { file: null, fileName: null, tests: [], values: [], critical: false, comment: '', confirmed: false,
    interpreterName: '', interpreterReg: '', interpreterHpr: '', conclusion: '', removed: [] };
}

/** True once anything was typed, chosen or uploaded (or typed values were set aside to compare). */
export function isDirty(d: ReportDraft): boolean {
  return d.file !== null || d.tests.length > 0 || d.values.length > 0 || d.critical || d.comment.trim() !== ''
    || d.interpreterName.trim() !== '' || d.interpreterReg.trim() !== '' || d.conclusion.trim() !== ''
    || d.removed.length > 0;
}

/** The tests a report may cover now: those still waiting, and those marked not performed (Z-12). */
export function reportableTests(order: Pick<Schemas['LabOrderOut'], 'tests_pending' | 'tests_not_performed'>): Set<string> {
  return new Set([...order.tests_pending, ...order.tests_not_performed.map((n) => n.code)]);
}

/**
 * AA-3 (UX3-4, UX3-13): the draft after a re-read of the order. A ticked test the order no longer lets this report cover
 * (a colleague reported it) leaves the draft — with its typed values (and its parts'), kept aside to compare — and the
 * identity tick is cleared (the confirmation was given for another set of tests). Null when nothing changes.
 */
export function reconcileDraft(d: ReportDraft, order: Pick<Schemas['LabOrderOut'], 'tests_pending' | 'tests_not_performed'>,
  known: ReadonlyMap<string, Schemas['CatalogueTestOut']>): Partial<ReportDraft> | null {
  const allowed = reportableTests(order);
  const gone = d.tests.filter((t) => !allowed.has(t));
  if (gone.length === 0) return null;
  const keep = d.tests.filter((t) => allowed.has(t));
  const partsOf = (code: string) => new Set([code, ...(known.get(code)?.components ?? [])]);
  const keptCodes = new Set(keep.flatMap((t) => [...partsOf(t)]));
  const removed = gone.map((code) => ({ code, values: d.values.filter((v) => partsOf(code).has(v.test_code)
    && !keptCodes.has(v.test_code)) }));
  const moved = new Set(removed.flatMap((r) => r.values));
  return { tests: keep, values: d.values.filter((v) => !moved.has(v)), removed: [...d.removed, ...removed], confirmed: false };
}

/** Who reported a test, and when: the CURRENT report covering it (null parts when the results were not read yet). */
function reportedBy(code: string, results: Schemas['ResultsOut'] | null, ownLabId: string): { at: string | null; by: string | null } {
  const r = results?.reports.find((x) => x.status === 'CURRENT' && x.tests.includes(code));
  if (!r) return { at: null, by: null };
  return { at: formatClockIST(r.created_at), by: r.lab.id === ownLabId ? T.yourLab : r.lab.name };
}

function asValueOut(v: ValueDraft): Schemas['ValueOut'] {
  const i = toValueIn(v);
  const text = (x: string | number | null | undefined) => (x === null || x === undefined ? null : String(x));
  return { test_code: i.test_code, analyte: i.analyte ?? null, loinc_code: null, value_quantity: text(i.value_quantity),
    comparator: i.comparator ?? null, value_text: i.value_text ?? null, unit: i.unit ?? null,
    reference_low: text(i.reference_low), reference_high: text(i.reference_high), reference_text: i.reference_text ?? null,
    flag: i.flag ?? null, interpretation: null, comment: i.comment ?? null };
}

/** AA-3: the tests that left the draft, each named, with the typed values to compare (never sent). */
export function RemovedTests({ removed, names, results, ownLabId }: { removed: ReportDraft['removed'];
  names: Record<string, string>; results: Schemas['ResultsOut'] | null; ownLabId: string }) {
  if (removed.length === 0) return null;
  return (
    <section aria-label={T.compareTitle} data-testid="removed-tests">
      {removed.map((r) => {
        const who = reportedBy(r.code, results, ownLabId);
        return (
          <div key={r.code} className="notice tone-warning">
            <Icon name="alert" />
            <div>
              <p>{T.removedLine(names[r.code] ?? r.code, who.at, who.by)}</p>
              {r.values.length > 0 ? <div className="values">{r.values.map((v, i) => (
                <ResultValue key={`${v.test_code}-${i}`} value={asValueOut(v)} />))}</div> : null}
            </div>
          </div>
        );
      })}
    </section>
  );
}

/** AA-3: the form can no longer be offered (every test reported) but something was typed — said where the form was. */
export function UnsentDraft({ draft, names, results, ownLabId, onDiscard }: { draft: ReportDraft;
  names: Record<string, string>; results: Schemas['ResultsOut'] | null; ownLabId: string; onDiscard: () => void }) {
  return (
    <section aria-labelledby="unsent-title" className="op-box">
      <h2 id="unsent-title">{T.unsentTitle}</h2>
      <p role="alert">{T.unsentBody}</p>
      <RemovedTests removed={draft.removed} names={names} results={results} ownLabId={ownLabId} />
      {draft.values.length > 0 ? <div className="values">{draft.values.map((v, i) => (
        <ResultValue key={`${v.test_code}-${i}`} value={asValueOut(v)} />))}</div> : null}
      <button type="button" onClick={onDiscard}>{T.discard}</button>
    </section>
  );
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

export function ReportForm({ order, ageSex, catalogue, hfr, draft, onDraft, onSent, onConflict, results = null,
  ownLabId = '' }: {
  order: Schemas['LabOrderOut']; ageSex: string;
  /** AA-3: who reported a test that left the draft (the page's results read) and whether it was this lab. */
  results?: Schemas['ResultsOut'] | null; ownLabId?: string;
  catalogue: ReadonlyArray<Schemas['CatalogueTestOut']>;
  /** The lab has an HFR id: the pathologist and conclusion fields are shown from the start. */
  hfr: boolean;
  draft: ReportDraft; onDraft: (patch: Partial<ReportDraft> | ((d: ReportDraft) => Partial<ReportDraft>)) => void;
  onSent: (report: Schemas['ReportOut']) => void; onConflict: () => void;
}) {
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [valueErrors, setValueErrors] = useState<Array<Record<string, string>>>([]);
  const [askedStructured, setAskedStructured] = useState(false);
  const [outside, setOutside] = useState<ValueQuestion[] | null>(null);
  const formRef = useRef<HTMLFormElement>(null);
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
    // AA-3: only the tests with a visible tick — never one a re-read took out of the form.
    const allowed = reportableTests(order);
    const body: Schemas['ReportIn'] = { file_id: draft.file.file_id, tests: draft.tests.filter((t) => allowed.has(t)),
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
    // AA-2 (c), API3-8: a critical flag with the box unticked is a contradiction the API would settle as "critical".
    const flagged = draft.critical ? null : criticalFlagged(draft.values, valueTests);
    if (flagged) found.critical = T.criticalFlaggedUnticked(flagged.name, flagged.flag);
    Object.assign(found, structuredProblems(draft));
    setProblems(found);
    setValueErrors(perValue);
    if (Object.keys(found).length > 0 || !draft.file) return;
    const questions = valueQuestions(draft.values, valueTests);
    if (questions.length > 0) { setOutside(questions); return; }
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
    <form ref={formRef} noValidate onSubmit={submit} onKeyDown={noImplicitSubmit} aria-label={T.title}>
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
      <RemovedTests removed={draft.removed} names={names} results={results} ownLabId={ownLabId} />
      <ValuesEditor value={draft.values} onChange={(values) => onDraft({ values })} tests={valueTests} errors={valueErrors} />
      {problems.values ? <p className="field-error"><Icon name="alert" /> {problems.values}</p> : null}
      <div className={problems.critical ? 'field has-error' : 'field'}>
        <label className="block" htmlFor="report-critical">
          <input id="report-critical" type="checkbox" checked={draft.critical} aria-describedby="report-critical-hint"
            onChange={(e) => onDraft({ critical: e.target.checked })} /> {T.critical}
        </label>
        <p id="report-critical-hint" className="hint">{order.no_doctor ? T.criticalHintNoDoctor : T.criticalHint}</p>
        {problems.critical ? <p className="field-error"><Icon name="alert" /> {problems.critical}</p> : null}
      </div>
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
    <ValueQuestions questions={outside} busy={write.busy} formRef={formRef}
      onSend={() => { setOutside(null); send(); }} onBack={() => setOutside(null)} />
    </>
  );
}

/**
 * AA-2 (b) / UX3-9: the values to ask about, one line each, named by row. "Go back" focuses the first named row's flag
 * (after the dialog has handed focus back to what opened it).
 */
export function ValueQuestions({ questions, busy, formRef, onSend, onBack }: {
  questions: ValueQuestion[] | null; busy: boolean;
  formRef: { current: HTMLFormElement | null }; onSend: () => void; onBack: () => void;
}) {
  const onlyUnflagged = (questions ?? []).every((q) => !q.flagged);
  return (
    <ConfirmDialog open={questions !== null} title={T.outsideTitle} confirmLabel={onlyUnflagged ? T.sendWithoutFlag : T.sendAsTyped}
      cancelLabel={T.chooseFlag} busy={busy} onConfirm={onSend}
      onCancel={() => {
        const first = questions?.[0]?.row;
        onBack();
        if (first !== undefined) setTimeout(() => focusFlag(formRef.current, first), 0);
      }}>
      {(questions ?? []).map((q) => <p key={q.line}>{q.line}</p>)}
      <p className="hint">{T.outsideNote}</p>
    </ConfirmDialog>
  );
}
