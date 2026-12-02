import { formatOrderCode } from '../format/codes';
import { TEXT } from '../text/en';

/** The order's reference (short_ref, derived from its id). */
export function OrderReference({ value }: { value: string }) {
  return <span className="order-code"><span className="muted">{TEXT.labels.orderReference}: </span><span className="mono">{formatOrderCode(value)}</span></span>;
}

/** The "decide later" code the patient shows at a lab — a different thing from the reference, labelled differently. */
export function LabCode({ value }: { value: string }) {
  return <span className="order-code"><span className="muted">{TEXT.labels.labCode}: </span><span className="mono">{formatOrderCode(value)}</span></span>;
}
