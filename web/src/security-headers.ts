/**
 * Headers for every HTML/asset answer the web app's own server gives (the Vite preview now, the hosting proxy later).
 * The exact values are fixed by the plan's Global Constraints; changing one is an owner-visible decision.
 * This file is imported by vite.config.ts (Node) as well as tests: it must not touch browser APIs.
 */

/** The API the dev server and the preview proxy forward `/api/*` to. Same origin for the browser: no CORS. */
export const API_TARGET = 'http://127.0.0.1:8300';

export const SECURITY_HEADERS: Readonly<Record<string, string>> = Object.freeze({
  'Content-Security-Policy': [
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self' data:",
    "font-src 'self'",
    "connect-src 'self'",
    "frame-src 'none'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join('; '),
  'Referrer-Policy': 'no-referrer',
  'X-Content-Type-Options': 'nosniff',
  'Cross-Origin-Opener-Policy': 'same-origin',
  'Cross-Origin-Resource-Policy': 'same-origin',
  'Permissions-Policy': 'geolocation=(self), camera=(), microphone=()',
});

const IMMUTABLE = 'public, max-age=31536000, immutable';

/** Hashed build files under /assets/ never change; everything else (HTML above all) is never stored. */
export function cacheControlFor(path: string): string {
  return path.startsWith('/assets/') ? IMMUTABLE : 'no-store';
}
