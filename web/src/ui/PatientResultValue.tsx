import type { ValueOut } from '../api/types';
import { TEXT } from '../text/en';
import { FLAG_PLAIN } from '../text/flags';
import { numericRange, valueText } from './range';

/**
 * One result on the PATIENT's pages. It renders ONLY: the test (its name from the order, and a panel component's
 * name), the value with comparator and unit, the range, and the flag in plain words. There is deliberately no prop or
 * branch for the lab's comment, interpretation, conclusion or interpreter (design: the patient never sees lab free
 * text) — do not add one.
 */
export function PatientResultValue({ value, name }: { value: ValueOut; name: string }) {
  const range = numericRange(value);
  const test = value.analyte ? `${name} — ${value.analyte}` : name;
  return (
    <div className="result-value">
      <div className="result-test"><span dir="auto">{test}</span></div>
      <div className="result-number mono">{valueText(value)}</div>
      <div className="result-range">
        <span className="muted">{TEXT.results.range}: </span>
        {range ? <span className="mono">{range}</span> : null}
        {value.reference_text ? <span className="mono" dir="auto">{range ? ' · ' : ''}{value.reference_text}</span> : null}
        {!range && !value.reference_text ? <span>{TEXT.results.noRange}</span> : null}
      </div>
      {value.flag ? <div className="result-flag">{FLAG_PLAIN[value.flag]}</div> : null}
    </div>
  );
}
