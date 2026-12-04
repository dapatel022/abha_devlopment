import { groupedMobile, indianMobile } from '../format/phone';

/** "+918012345678" → "+91 80123 45678" (a mobile, read back in groups); any other number as stored. */
export function groupedPhone(stored: string): string {
  const mobile = indianMobile(stored);
  return mobile ? groupedMobile(mobile) : stored;
}

/**
 * A number to call (web review r2, Z-5): a `tel:` link only for a number made of digits with an optional leading `+`
 * (6–15 digits) — anything else is shown as text, never put in a link. `label` gets the grouped number.
 */
export function PhoneLink({ phone, label }: { phone: string; label: (grouped: string) => string }) {
  const grouped = groupedPhone(phone);
  if (!/^\+?\d{6,15}$/.test(phone)) return <span className="mono">{label(grouped)}</span>;
  return <a className="button" href={`tel:${phone}`}>{label(grouped)}</a>;
}
