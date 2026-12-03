/**
 * Request paths built from values (web review r1, Y-13 / SEC-1). A value typed by a person or taken from the address
 * bar can carry `../`, `?` or `#`: the browser would resolve `/payments/../../members/<id>/unsuspend#/reverse` to a
 * DIFFERENT authenticated route. Every value interpolated into an API path goes through `apiPath`, which refuses
 * anything but letters, digits, `_` and `-` (UUIDs, catalogue codes, onf_ tokens) BEFORE any request is made —
 * `encodeURIComponent('..')` is still `..`, so encoding alone is not enough. Query strings go through `withQuery`.
 * scripts/check-safety.mjs refuses a raw `${…}` in an `/api/v1/…` template literal anywhere else.
 */
import { ApiError, CLIENT_CODES } from './errors';
import type { ApiPath } from './client';
import { TEXT } from '../text/en';

const SAFE_SEGMENT = /^[A-Za-z0-9_-]+$/;
export const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function isUuid(value: string): boolean {
  return UUID_PATTERN.test(value);
}

export function badPath(): ApiError {
  return new ApiError(400, CLIENT_CODES.badPath, TEXT.errors.badPath, null);
}

/** apiPath`/api/v1/admin/members/${id}/suspend` — each value checked, then encoded. */
export function apiPath(strings: TemplateStringsArray, ...values: Array<string | number>): ApiPath {
  let out = strings[0] ?? '';
  values.forEach((raw, i) => {
    const value = String(raw);
    if (!SAFE_SEGMENT.test(value)) throw badPath();
    out += encodeURIComponent(value) + (strings[i + 1] ?? '');
  });
  if (!out.startsWith('/api/v1/')) throw badPath();
  return out as ApiPath;
}

/** `path?name=value&…` — every name and value encoded; undefined and null values left out. */
export function withQuery(path: ApiPath, query: Record<string, string | number | boolean | null | undefined>): ApiPath {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(query)) {
    if (value !== undefined && value !== null) params.set(name, String(value));
  }
  const text = params.toString();
  return (text ? `${path}?${text}` : path) as ApiPath;
}
