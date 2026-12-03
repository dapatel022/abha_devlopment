/** "9876543210", "+91 98765 43210", "098765 43210" → the 10 digits of an Indian mobile number, else null. */
export function indianMobile(typed: string): string | null {
  let digits = typed.replace(/[\s-]/g, '');
  if (digits.startsWith('+91')) digits = digits.slice(3);
  else if (digits.length === 12 && digits.startsWith('91')) digits = digits.slice(2);
  else if (digits.length === 11 && digits.startsWith('0')) digits = digits.slice(1);
  return /^[6-9]\d{9}$/.test(digits) ? digits : null;
}
