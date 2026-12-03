/** "9876543210", "+91 98765 43210", "098765 43210" → the 10 digits of an Indian mobile number, else null. */
export function indianMobile(typed: string): string | null {
  let digits = typed.replace(/[\s-]/g, '');
  if (digits.startsWith('+91')) digits = digits.slice(3);
  else if (digits.length === 12 && digits.startsWith('91')) digits = digits.slice(2);
  else if (digits.length === 11 && digits.startsWith('0')) digits = digits.slice(1);
  return /^[6-9]\d{9}$/.test(digits) ? digits : null;
}

/** "9812340401" → "+91 98123 40401": read back in groups so a wrong digit is seen (web review r1, UX-2). */
export function groupedMobile(tenDigits: string): string {
  return `+91 ${tenDigits.slice(0, 5)} ${tenDigits.slice(5)}`;
}
