/**
 * The lab sends a report (plan WEB A16): the raw PDF is uploaded first (PdfUpload — POST …/report-files), then
 * attached with POST /api/v1/lab/orders/{id}/reports {file_id, tests, values, critical, comment} with ONE
 * Idempotency-Key per intent (a double click or a retry after a lost answer attaches one report).
 * Before the attach, positive identification (W-7): "This report is for <name>, <age/sex>, order <ABCD-EFGH>. I confirm
 * it is this patient's report." — nothing is sent until it is ticked. Reported and still-waiting tests by name; the
 * report may cover some or all of the PENDING tests. The comment reaches the doctor, never the patient; written values
 * (≤ 40) and written ranges (≤ 60) reach the patient and say so. A suspended lab still reports orders it accepted
 * (R-01) — the page never hides the form for it. Refusals (VALUE_DIFFERS naming the test, CORRECTION_REQUIRED, …) are
 * shown as sent; 409 ORDER_STATE_CONFLICT re-reads the order.
 */
import { useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { LabOrderOutB7 } from '../../api/b7-types';
import type { Schemas } from '../../api/types';
import { formatOrderCode } from '../../format/codes';
import { LT } from '../../text/lab';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { useApi } from '../../ui/useApi';
import { useIntentKey } from '../../ui/intent';
import { asApiError, useWrite } from '../../ui/useWrite';
import { PdfUpload } from './PdfUpload';
import { checkValue, toValueIn, ValuesEditor, type ValueDraft } from './ValuesEditor';

const T = LT.report;

export function ReportForm({ order, ageSex, onSent, onConflict }: {
  order: LabOrderOutB7; ageSex: string; onSent: (report: Schemas['ReportOut']) => void; onConflict: () => void;
}) {
  const catalogue = useApi<Schemas['CataloguePage']>((signal) => api('GET', '/api/v1/catalogue/tests', { signal }), [],
    { isEmpty: () => false });
  const [file, setFile] = useState<Schemas['FileUploaded'] | null>(null);
  const [tests, setTests] = useState<string[]>([]);
  const [values, setValues] = useState<ValueDraft[]>([]);
  const [critical, setCritical] = useState(false);
  const [comment, setComment] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [valueErrors, setValueErrors] = useState<Array<Record<string, string>>>([]);
  const intent = useIntentKey();
  const write = useWrite();

  const names: Record<string, string> = Object.fromEntries(order.tests.map((t) => [t.code, t.name]));
  const known = new Map((catalogue.data?.items ?? []).map((t) => [t.code, t]));
  // A value may be for a chosen test or a component of a chosen panel (ValueIn.test_code).
  const valueTests: Array<{ code: string; name: string }> = [];
  const offered = new Set<string>();
  const offer = (code: string, name: string) => { if (!offered.has(code)) { offered.add(code); valueTests.push({ code, name }); } };
  for (const code of tests) {
    offer(code, names[code] ?? code);
    for (const part of known.get(code)?.components ?? []) offer(part, known.get(part)?.name ?? part);
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const found: Record<string, string> = {};
    if (!file) found.file = LT.upload.needFile;
    if (tests.length === 0) found.tests = T.needTests;
    if (comment.length > 1000) found.comment = T.errors.reportComment;
    const perValue = values.map(checkValue);
    if (perValue.some((v) => Object.keys(v).length > 0)) found.values = T.errors.fixValues;
    if (!confirmed) found.confirm = T.needConfirm;
    setProblems(found);
    setValueErrors(perValue);
    if (Object.keys(found).length > 0 || !file) return;
    const body: Schemas['ReportIn'] = { file_id: file.file_id, tests, values: values.map(toValueIn), critical,
      ...(comment.trim() ? { comment: comment.trim() } : {}) };
    void write.run(async () => {
      let out: Schemas['ReportOut'];
      try {
        out = await intent.run(body, (idempotencyKey) => api<Schemas['ReportOut']>('POST',
          apiPath`/api/v1/lab/orders/${order.id}/reports`, { body, idempotencyKey }));
      } catch (err) {
        const refused = asApiError(err);
        if (refused.code === 'ORDER_STATE_CONFLICT') onConflict();
        throw refused;
      }
      onSent(out);
    });
  }

  return (
    <form noValidate onSubmit={submit} aria-label={T.title}>
      <h2>{T.title}</h2>
      <dl className="facts">
        <dt>{T.reportedSoFar}</dt>
        <dd>{order.tests_reported.length ? order.tests_reported.map((c) => names[c] ?? c).join(', ') : T.nothingYet}</dd>
        <dt>{T.waiting}</dt>
        <dd>{order.tests_pending.map((c) => names[c] ?? c).join(', ')}</dd>
      </dl>
      <PdfUpload orderId={order.id} uploaded={file} onUploaded={setFile} />
      {problems.file ? <p className="field-error"><Icon name="alert" /> {problems.file}</p> : null}
      <fieldset className={problems.tests ? 'field has-error' : 'field'}>
        <legend>{T.which}</legend>
        <p className="hint">{T.whichHint}</p>
        {order.tests_pending.map((code) => (
          <label key={code} className="block">
            <input type="checkbox" checked={tests.includes(code)}
              onChange={(e) => setTests(e.target.checked ? [...tests, code] : tests.filter((c) => c !== code))} />{' '}
            {names[code] ?? code} <span className="mono code">{code}</span>
          </label>
        ))}
        {problems.tests ? <p className="field-error"><Icon name="alert" /> {problems.tests}</p> : null}
      </fieldset>
      <ValuesEditor value={values} onChange={setValues} tests={valueTests} errors={valueErrors} />
      {problems.values ? <p className="field-error"><Icon name="alert" /> {problems.values}</p> : null}
      <label className="block" htmlFor="report-critical">
        <input id="report-critical" type="checkbox" checked={critical} aria-describedby="report-critical-hint"
          onChange={(e) => setCritical(e.target.checked)} /> {T.critical}
      </label>
      <p id="report-critical-hint" className="hint">{T.criticalHint}</p>
      <Field label={T.comment} hint={T.commentHint} error={problems.comment}>
        {(p) => <textarea {...p} rows={3} maxLength={1000} value={comment} onChange={(e) => setComment(e.target.value)} />}
      </Field>
      <div className={problems.confirm ? 'field has-error' : 'field'}>
        <label className="block">
          <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />{' '}
          <strong>{T.confirm(order.patient.full_name, ageSex, formatOrderCode(order.short_ref))}</strong>
        </label>
        {problems.confirm ? <p className="field-error"><Icon name="alert" /> {problems.confirm}</p> : null}
      </div>
      <ErrorNotice error={write.error} />
      <button type="submit" className="primary" disabled={write.busy}>{write.busy ? T.sending : T.send}</button>
    </form>
  );
}
