import type { ValueOut } from '../api/types';
import { TEXT } from '../text/en';
import { FlagBadge } from './FlagBadge';
import { TestName } from './TestName';
import { numericRange, valueText } from './range';

/** One result for CLINICIANS: test name + code, value/comparator/unit verbatim in monospace, the lab's range, flag,
 *  the lab's comment and interpretation. Never used on patient pages (PatientResultValue is). */
export function ResultValue({ value }: { value: ValueOut }) {
  const range = numericRange(value);
  return (
    <div className="result-value">
      <div className="result-test">
        <TestName code={value.test_code} />
        {value.analyte ? <> — <span dir="auto">{value.analyte}</span></> : null}
      </div>
      <div className="result-number mono">{valueText(value)}</div>
      <div className="result-range">
        <span className="muted">{TEXT.results.range}: </span>
        {range ? <span className="mono">{range}</span> : null}
        {value.reference_text ? <span className="mono" dir="auto">{range ? ' · ' : ''}{value.reference_text}</span> : null}
        {!range && !value.reference_text ? <span>{TEXT.results.noRange}</span> : null}
      </div>
      <div className="result-flag"><FlagBadge flag={value.flag} /></div>
      {value.interpretation ? (
        <div><span className="muted">{TEXT.results.interpretation}: </span><span className="mono">{value.interpretation}</span></div>
      ) : null}
      {value.comment ? (
        <div><span className="muted">{TEXT.results.labComment}: </span><span dir="auto">{value.comment}</span></div>
      ) : null}
    </div>
  );
}
