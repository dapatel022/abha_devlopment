/**
 * A fake API for page tests: `fetch` answers from a table of "METHOD /path" handlers (path without the query; a
 * handler may also be keyed with the query). Unknown routes answer 404 so a page never silently gets nothing.
 * Every call is recorded with its headers and parsed body.
 */
import { vi } from 'vitest';

export interface Seen { method: string; path: string; url: string; headers: Headers; body: unknown }
export type Handler = (call: Seen) => Response | Promise<Response>;

export function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

export function refusal(status: number, code: string, message = 'Refused', field: string | null = null): Response {
  return json(status, { detail: { code, message, field } });
}

export function fakeServer(handlers: Record<string, Handler>) {
  const calls: Seen[] = [];
  const table = { ...handlers };
  const fetchMock = vi.fn(async (url: string, init: RequestInit = {}) => {
    const method = (init.method ?? 'GET').toUpperCase();
    const path = url.split('?')[0] ?? url;
    let body: unknown = init.body;
    if (typeof init.body === 'string') { try { body = JSON.parse(init.body); } catch { body = init.body; } }
    const call: Seen = { method, path, url, headers: new Headers(init.headers), body };
    calls.push(call);
    const handler = table[`${method} ${url}`] ?? table[`${method} ${path}`];
    return handler ? handler(call) : refusal(404, 'NOT_FOUND', 'Not Found');
  });
  vi.stubGlobal('fetch', fetchMock);
  return {
    calls,
    on(route: string, handler: Handler) { table[route] = handler; },
    called(route: string): Seen[] {
      const [m, p] = route.split(' ');
      return calls.filter((c) => c.method === m && c.path === p);
    },
  };
}
