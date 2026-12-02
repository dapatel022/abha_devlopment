/** Money is integer paise from the API (plan: never floating point). On screen: ₹12,34,567.89 (Indian grouping). */

const MINUS = '−';

function groupIndian(digits: string): string {
  if (digits.length <= 3) return digits;
  const last3 = digits.slice(-3);
  let rest = digits.slice(0, -3);
  const groups: string[] = [];
  while (rest.length > 2) {
    groups.unshift(rest.slice(-2));
    rest = rest.slice(0, -2);
  }
  if (rest) groups.unshift(rest);
  return `${groups.join(',')},${last3}`;
}

export function formatPaise(p: number): string {
  if (!Number.isSafeInteger(p)) throw new Error('money must be a whole number of paise');
  const abs = Math.abs(p);
  const rupees = groupIndian(String(Math.trunc(abs / 100)));
  const paise = String(abs % 100).padStart(2, '0');
  return `${p < 0 ? MINUS : ''}₹${rupees}.${paise}`;
}

/** Typed rupees ("1,234.50", "₹ 12") to integer paise by STRING arithmetic — `parseFloat('0.29') * 100` is 28.999…. */
export function parseRupeesToPaise(s: string): number {
  const cleaned = s.replace(/[\s₹,]/g, '');
  const decimals = /^\d+\.(\d{3,})$/.exec(cleaned);
  if (decimals) throw new Error('at most 2 decimals');
  const m = /^(\d+)(?:\.(\d{1,2}))?$/.exec(cleaned);
  if (!m) throw new Error('not an amount in rupees');
  const whole = m[1] ?? '0';
  const frac = (m[2] ?? '').padEnd(2, '0');
  const digits = (whole + frac).replace(/^0+(?=\d)/, '');
  const value = Number(digits);
  if (!Number.isSafeInteger(value)) throw new Error('amount too large');
  return value;
}
