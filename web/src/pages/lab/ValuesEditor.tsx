/**
 * Typed result values for a lab report (plan WEB A16; backend/app/results/schemas.py ValueIn). Optional on the web page
 * (a session may attach the PDF alone). Each value: the test (an ordered test or a component of an ordered panel, by
 * name), an optional analyte, EITHER a number — sent as the typed decimal STRING (`Quantity` is a Decimal; never
 * through `Number`) with an optional comparator — OR written words (≤ 40, the patient sees it), unit, the lab's range
 * as numbers and/or written (≤ 60, the patient sees it), the lab's flag in words, and a comment for the doctor only.
 */
import type { ResultFlag, Schemas } from '../../api/types';
import { FLAG_TEXT } from '../../text/flags';
import { LT } from '../../text/lab';
import { Field } from '../../ui/Field';

const T = LT.report;
const E = T.errors;
const DECIMAL = /^-?\d{1,12}(\.\d{1,8})?$/;
const FLAGS = Object.keys(FLAG_TEXT) as ResultFlag[];

export interface ValueDraft {
  test_code: string; analyte: string; kind: 'number' | 'written'; comparator: '' | '<' | '<=' | '>' | '>=';
  quantity: string; text: string; unit: string; low: string; high: string; rangeText: string; flag: ResultFlag | '';
  comment: string;
}

export function emptyValue(): ValueDraft {
  return { test_code: '', analyte: '', kind: 'number', comparator: '', quantity: '', text: '', unit: '', low: '', high: '',
    rangeText: '', flag: '', comment: '' };
}

function digitsOk(s: string): boolean {
  const v = s.trim();
  return DECIMAL.test(v) && v.replace(/[-.]/g, '').length <= 20;
}

/** Problems per field of one value (empty when it can be sent). */
export function checkValue(v: ValueDraft): Record<string, string> {
  const e: Record<string, string> = {};
  if (!v.test_code) e.test = E.test;
  if (v.kind === 'number') {
    if (!digitsOk(v.quantity)) e.quantity = E.quantity;
  } else if (v.text.trim().length < 1 || v.text.trim().length > 40) e.text = E.text;
  if (v.unit.trim().length > 30) e.unit = E.unit;
  if (v.low.trim() && !digitsOk(v.low)) e.low = E.range;
  if (v.high.trim() && !digitsOk(v.high)) e.high = E.range;
  if (!e.low && !e.high && v.low.trim() && v.high.trim() && Number(v.low) > Number(v.high)) e.high = E.rangeOrder;
  if (v.rangeText.trim().length > 60) e.rangeText = E.rangeText;
  if (v.comment.length > 500) e.comment = E.comment;
  return e;
}

/**
 * Web review r2 (Z-1): a typed number (no comparator) outside the typed NUMERIC range, with no flag chosen — the form
 * asks before sending. Numbers are compared only to ask; nothing here becomes a flag. Null when there is nothing to ask.
 */
export function outsideTypedRange(v: ValueDraft): { side: 'above' | 'below'; range: string } | null {
  if (v.kind !== 'number' || v.flag || v.comparator || Object.keys(checkValue(v)).length > 0) return null;
  const q = Number(v.quantity.trim());
  const low = v.low.trim();
  const high = v.high.trim();
  if (!low && !high) return null;
  const range = low && high ? `${low}–${high}` : low ? `from ${low}` : `up to ${high}`;
  if (high && q > Number(high)) return { side: 'above', range };
  if (low && q < Number(low)) return { side: 'below', range };
  return null;
}

/** The API's ValueIn: only the fields given, the number exactly as typed. */
export function toValueIn(v: ValueDraft): Schemas['ValueIn'] {
  const out: Schemas['ValueIn'] = { test_code: v.test_code };
  if (v.analyte.trim()) out.analyte = v.analyte.trim();
  if (v.kind === 'number') {
    out.value_quantity = v.quantity.trim();
    if (v.comparator) out.comparator = v.comparator;
  } else {
    out.value_text = v.text.trim();
  }
  if (v.unit.trim()) out.unit = v.unit.trim();
  if (v.low.trim()) out.reference_low = v.low.trim();
  if (v.high.trim()) out.reference_high = v.high.trim();
  if (v.rangeText.trim()) out.reference_text = v.rangeText.trim();
  if (v.flag) out.flag = v.flag;
  if (v.comment.trim()) out.comment = v.comment.trim();
  return out;
}

export function ValuesEditor({ value, onChange, tests, errors }: {
  value: ValueDraft[]; onChange: (rows: ValueDraft[]) => void;
  /** The codes a value may be for, with their names, in the order to offer them. */
  tests: Array<{ code: string; name: string }>;
  errors: Array<Record<string, string>>;
}) {
  const set = (i: number, patch: Partial<ValueDraft>) => onChange(value.map((r, k) => (k === i ? { ...r, ...patch } : r)));
  return (
    <section aria-labelledby="values-title">
      <h3 id="values-title">{T.valuesTitle}</h3>
      <p className="hint">{T.valuesHint}</p>
      {value.map((v, i) => {
        const err = errors[i] ?? {};
        const n = i + 1;
        return (
          // Rows have no id of their own: the index is their identity while typing.
          <fieldset key={i} className="op-box">
            <legend>{T.valueLegend(n)}</legend>
            <Field label={T.test} required error={err.test}>
              {(p) => (
                <select {...p} value={v.test_code} onChange={(e) => set(i, { test_code: e.target.value })}>
                  <option value="">{T.chooseTest}</option>
                  {tests.map((t) => <option key={t.code} value={t.code}>{t.name} ({t.code})</option>)}
                </select>
              )}
            </Field>
            <Field label={T.analyte}>
              {(p) => <input {...p} maxLength={80} value={v.analyte} onChange={(e) => set(i, { analyte: e.target.value })} />}
            </Field>
            <fieldset>
              <legend>{T.kind}</legend>
              <label><input type="radio" name={`kind-${i}`} checked={v.kind === 'number'} onChange={() => set(i, { kind: 'number' })} /> {T.number}</label>{' '}
              <label><input type="radio" name={`kind-${i}`} checked={v.kind === 'written'} onChange={() => set(i, { kind: 'written' })} /> {T.written}</label>
            </fieldset>
            {v.kind === 'number' ? (
              <>
                <Field label={T.comparator}>
                  {(p) => (
                    <select {...p} value={v.comparator} onChange={(e) => set(i, { comparator: e.target.value as ValueDraft['comparator'] })}>
                      <option value="">{T.comparatorNone}</option>
                      {(['<', '<=', '>', '>='] as const).map((c) => <option key={c} value={c}>{c}</option>)}
                    </select>
                  )}
                </Field>
                <Field label={T.quantity} hint={T.quantityHint} required error={err.quantity}>
                  {(p) => <input {...p} className="mono" inputMode="decimal" value={v.quantity}
                    onChange={(e) => set(i, { quantity: e.target.value })} />}
                </Field>
              </>
            ) : (
              <Field label={T.text} hint={T.textHint} required error={err.text}>
                {(p) => <input {...p} maxLength={40} value={v.text} onChange={(e) => set(i, { text: e.target.value })} />}
              </Field>
            )}
            <Field label={T.unit} error={err.unit}>
              {(p) => <input {...p} className="mono" maxLength={30} value={v.unit} onChange={(e) => set(i, { unit: e.target.value })} />}
            </Field>
            <Field label={T.low} error={err.low}>
              {(p) => <input {...p} className="mono" inputMode="decimal" value={v.low} onChange={(e) => set(i, { low: e.target.value })} />}
            </Field>
            <Field label={T.high} error={err.high}>
              {(p) => <input {...p} className="mono" inputMode="decimal" value={v.high} onChange={(e) => set(i, { high: e.target.value })} />}
            </Field>
            <Field label={T.rangeText} hint={T.rangeTextHint} error={err.rangeText}>
              {(p) => <input {...p} maxLength={60} value={v.rangeText} onChange={(e) => set(i, { rangeText: e.target.value })} />}
            </Field>
            <Field label={T.flag}>
              {(p) => (
                <select {...p} value={v.flag} onChange={(e) => set(i, { flag: e.target.value as ResultFlag | '' })}>
                  <option value="">{T.noFlag}</option>
                  {FLAGS.map((f) => <option key={f} value={f}>{FLAG_TEXT[f].label}</option>)}
                </select>
              )}
            </Field>
            <Field label={T.valueComment} hint={T.valueCommentHint} error={err.comment}>
              {(p) => <textarea {...p} rows={2} maxLength={500} value={v.comment} onChange={(e) => set(i, { comment: e.target.value })} />}
            </Field>
            <button type="button" onClick={() => onChange(value.filter((_, k) => k !== i))}>{T.removeValue(n)}</button>
          </fieldset>
        );
      })}
      <button type="button" onClick={() => onChange([...value, emptyValue()])}>{T.addValue}</button>
    </section>
  );
}
