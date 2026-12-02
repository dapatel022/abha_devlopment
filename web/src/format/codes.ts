/**
 * Two different 8-character codes are shown as ABCD-EFGH and must never be confused (labels in text/en.ts):
 * the order REFERENCE (`short_ref`, from the order id — names nobody) and the "decide later" CODE TO SHOW AT THE LAB.
 * normaliseOrderCode mirrors backend/app/orders/patients.py:normalise_code (Crockford base32 without I, L, O, U).
 */
const ALPHABET = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
const LENGTH = 8;

export function normaliseOrderCode(input: string): string | null {
  const value = (input ?? '').toUpperCase().replace(/[-\s]/g, '').replace(/O/g, '0').replace(/[IL]/g, '1');
  if (value.length !== LENGTH || [...value].some((ch) => !ALPHABET.includes(ch))) return null;
  return value;
}

export function formatOrderCode(raw: string): string {
  const plain = raw.replace(/-/g, '');
  return plain.length === LENGTH ? `${plain.slice(0, 4)}-${plain.slice(4)}` : raw;
}
