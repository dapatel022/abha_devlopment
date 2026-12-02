import type { ValueOut } from '../api/types';
import { TEXT } from '../text/en';

/** The value exactly as the lab sent it: comparator, number (a string — never parsed, so 13.50 stays 13.50), unit. */
export function valueText(v: ValueOut): string {
  if (v.value_quantity === null) return v.value_text ?? '';
  const number = v.comparator ? `${v.comparator} ${v.value_quantity}` : v.value_quantity;
  return v.unit ? `${number} ${v.unit}` : `${number} ${TEXT.results.noUnit}`;
}

/** The lab's numeric range in words ("3.5 to 5.0 mmol/L"), or null when it sent none. */
export function numericRange(v: ValueOut): string | null {
  const unit = v.unit ? ` ${v.unit}` : '';
  if (v.reference_low !== null && v.reference_high !== null) return TEXT.results.rangeBoth(v.reference_low, v.reference_high) + unit;
  if (v.reference_low !== null) return TEXT.results.rangeLowOnly(v.reference_low) + unit;
  if (v.reference_high !== null) return TEXT.results.rangeHighOnly(v.reference_high) + unit;
  return null;
}
