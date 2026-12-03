/**
 * Where to go after signing in. Only a path INSIDE this app: never another site (`//evil.example`, `/\evil`,
 * `%2F%2Fevil`, `https://x`, `javascript:`), never a patient link (`/o…` carries a patient token in its fragment), never
 * an invite or key-claim link with its token (`/join/oni_…`, `/claim-key/oni_…` — web review r1, SEC-10).
 */
const BASE = 'https://app.invalid';

export function safeNext(raw: string | null | undefined): string {
  if (!raw) return '/';
  let decoded: string;
  try { decoded = decodeURIComponent(raw); } catch { return '/'; }
  for (const v of [raw, decoded]) {
    if (!v.startsWith('/') || v.startsWith('//') || v.includes('\\') || v.includes('#')
      || /[\u0000-\u001f\u007f]/.test(v) || /^\/o(?:[/?]|$)/.test(v) || /^\/(?:join|claim-key)\/[^/?]/.test(v)) return '/';
  }
  try {
    if (new URL(raw, BASE).origin !== BASE) return '/';
  } catch {
    return '/';
  }
  return raw;
}
