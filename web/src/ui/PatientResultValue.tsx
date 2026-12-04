import type { ValueOut } from '../api/types';
import { TEXT } from '../text/en';
import { FLAG_PLAIN, FLAG_TEXT } from '../text/flags';
import { Icon } from './Icon';
import { numericRange, valueText } from './range';

/** A mark on ONE value (web review r1, Y-6): corrected later (with the newer value), or withdrawn by the lab. */
export type ValueMark = { kind: 'corrected'; newer: string | null } | { kind: 'withdrawn' };

/**
 * One result on the PATIENT's pages. It renders ONLY: the test (its NAME as the API sends it — `test_name`, plan WEB
 * B9 — and a panel component's analyte), the value with comparator and unit, the range, the flag as icon + colour + plain words (critical set apart)
 * — with NO flag, "the lab did not mark this value" and never a range status (web review r2, Z-1),
 * and the value's own mark when it was corrected or withdrawn later. There is deliberately no prop or branch for the
 * lab's comment, interpretation, conclusion or interpreter (design: the patient never sees lab free text) — do not add
 * one.
 */
export function PatientResultValue({ value, name, mark, testId, noDoctor = false }: {
  value: ValueOut; name: string; mark?: ValueMark | null; testId?: string;
  /** Web review r3 (UX3-11): the order has no doctor (a family app's order) — never "ask your doctor". */
  noDoctor?: boolean;
}) {
  const range = numericRange(value);
  // A component's analyte adds to the test's name ("Complete blood count — Neutrophils"); one equal to the name (HB
  // named "Haemoglobin" by the API, analyte "Haemoglobin") is not said twice.
  const analyte = value.analyte?.trim();
  const test = analyte && analyte.toLocaleLowerCase() !== name.trim().toLocaleLowerCase() ? `${name} — ${analyte}` : name;
  const flag = value.flag ? FLAG_TEXT[value.flag] : null;
  const critical = !mark && flag?.tone === 'critical';
  return (
    <div className={`result-value${mark ? ' value-superseded' : ''}${critical ? ' value-critical' : ''}`}
      data-testid={testId}>
      <div className="result-test"><span dir="auto">{test}</span></div>
      {mark ? (
        <p className="notice tone-warning value-mark">
          <Icon name="alert" />
          {mark.kind === 'withdrawn' ? TEXT.results.withdrawnMark
            : <span>{TEXT.results.correctedMark}{mark.newer ? <>: <strong className="mono">{mark.newer}</strong></> : null}</span>}
        </p>
      ) : null}
      <div className="result-number mono">{valueText(value)}</div>
      <div className="result-range">
        <span className="muted">{TEXT.results.range}: </span>
        {range ? <span className="mono">{range}</span> : null}
        {value.reference_text ? <span className="mono" dir="auto">{range ? ' · ' : ''}{value.reference_text}</span> : null}
        {!range && !value.reference_text ? <span>{TEXT.results.noRange}</span> : null}
      </div>
      {mark ? null : value.flag && flag ? (
        <div className={`result-flag badge tone-${flag.tone}`}><Icon name={flag.icon} />{FLAG_PLAIN[value.flag]}</div>
      ) : (
        // Z-1: no flag = no claim about the range (only the lab's NORMAL flag says "within its usual range"). A value
        // marked withdrawn or corrected shows no flag at all: its status is the mark (Z-2).
        <p className="result-flag muted"><Icon name="info" />{noDoctor ? TEXT.results.notMarkedNoDoctor : TEXT.results.notMarked}</p>
      )}
    </div>
  );
}
