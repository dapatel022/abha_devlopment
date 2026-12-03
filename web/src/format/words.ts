/**
 * An amount of money in words, Indian numbering (crore, lakh, thousand) — read back before an operator records or
 * waives money, so "118000" typed for ₹1,180.00 is caught (web review r1, Y-7 / UX-13). Operator pages only (English).
 */
const ONES = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve',
  'thirteen', 'fourteen', 'fifteen', 'sixteen', 'seventeen', 'eighteen', 'nineteen'];
const TENS = ['', '', 'twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety'];

function below100(n: number): string {
  if (n < 20) return ONES[n]!;
  const t = TENS[Math.floor(n / 10)]!;
  return n % 10 ? `${t}-${ONES[n % 10]}` : t;
}

function below1000(n: number, last: boolean): string {
  const h = Math.floor(n / 100);
  const r = n % 100;
  const parts: string[] = [];
  if (h) parts.push(`${ONES[h]} hundred`);
  if (r) parts.push(h || last ? `and ${below100(r)}` : below100(r));
  return parts.join(' ');
}

/** Whole rupees in words: 117882 → "one lakh seventeen thousand eight hundred and eighty-two". */
export function numberInWords(n: number): string {
  if (!Number.isSafeInteger(n) || n < 0) throw new Error('a whole, non-negative number');
  if (n === 0) return 'zero';
  const crore = Math.floor(n / 10_000_000);
  const lakh = Math.floor((n % 10_000_000) / 100_000);
  const thousand = Math.floor((n % 100_000) / 1000);
  const rest = n % 1000;
  const parts: string[] = [];
  if (crore) parts.push(`${numberInWords(crore)} crore`);
  if (lakh) parts.push(`${below100(lakh)} lakh`);
  if (thousand) parts.push(`${below100(thousand)} thousand`);
  if (rest) parts.push(below1000(rest, parts.length > 0));
  return parts.join(' ');
}

/** Paise in words: 11788250 → "one lakh seventeen thousand eight hundred and eighty-two rupees and fifty paise". */
export function paiseInWords(paise: number): string {
  const rupees = Math.floor(Math.abs(paise) / 100);
  const p = Math.abs(paise) % 100;
  const words = `${numberInWords(rupees)} ${rupees === 1 ? 'rupee' : 'rupees'}`;
  return p ? `${words} and ${below100(p)} paise` : words;
}
