import type { Plugin } from 'vite';
import { SECURITY_HEADERS, cacheControlFor } from './security-headers';

type Req = { url?: string };
type Res = { setHeader(name: string, value: string | number | readonly string[]): unknown };

/**
 * Sets SECURITY_HEADERS and the per-path Cache-Control on every answer of `vite preview` (the built app), and keeps
 * them: Vite's own HTML handler later sets `Cache-Control: no-cache` (found by the live check), so every later
 * attempt to set one of these headers on the same answer is ignored. (Node's `writeHead(status, headers)` goes
 * through `setHeader` once a header was set, so that path is covered too.)
 * `/api/*` answers are left exactly as the API sent them (the API owns its headers, e.g. CSP: sandbox on PDFs).
 * Not applied to `vite dev`: the dev server's hot reload needs inline scripts the CSP forbids.
 */
export function previewHeadersPlugin(): Plugin {
  return {
    name: 'preview-security-headers',
    configurePreviewServer(server) {
      server.middlewares.use((req: Req, res: Res, next: () => void) => {
        const path = (req.url ?? '/').split('?')[0] ?? '/';
        if (!path.startsWith('/api/')) {
          const fixed: Record<string, string> = { ...SECURITY_HEADERS, 'Cache-Control': cacheControlFor(path) };
          const guarded = new Set(Object.keys(fixed).map((k) => k.toLowerCase()));
          for (const [name, value] of Object.entries(fixed)) res.setHeader(name, value);
          const original = res.setHeader.bind(res);
          res.setHeader = (name, value) => (guarded.has(name.toLowerCase()) ? res : original(name, value));
        }
        next();
      });
    },
  };
}
