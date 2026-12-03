import { existsSync } from 'node:fs';
import { join } from 'node:path';
import type { Plugin } from 'vite';
import { SECURITY_HEADERS, cacheControlFor } from './security-headers';

type Req = { url?: string };
type Res = { setHeader(name: string, value: string | number | readonly string[]): unknown; statusCode?: number;
  end?(body?: string): unknown };
type Server = { middlewares: { use(fn: (req: Req, res: Res, next: () => void) => void): unknown };
  config?: { root?: string; build?: { outDir?: string } } };

/**
 * Sets SECURITY_HEADERS and the per-path Cache-Control on every answer of `vite preview` (the built app), and keeps
 * them: Vite's own HTML handler later sets `Cache-Control: no-cache` (found by the live check), so every later
 * attempt to set one of these headers on the same answer is ignored. (Node's `writeHead(status, headers)` goes
 * through `setHeader` once a header was set, so that path is covered too.)
 * `/api/*` answers are left exactly as the API sent them (the API owns its headers, e.g. CSP: sandbox on PDFs).
 * Not applied to `vite dev`: the dev server's hot reload needs inline scripts the CSP forbids.
 */
export function previewHeadersPlugin(opts: { exists?: (path: string) => boolean } = {}): Plugin {
  return {
    name: 'preview-security-headers',
    configurePreviewServer(viteServer) {
      const server = viteServer as unknown as Server;
      const outDir = server.config?.build?.outDir;
      const dist = outDir ? join(server.config?.root ?? '', outDir) : null;
      // An /assets/ file that does not exist (an old chunk name after a redeploy) must not be answered with index.html
      // marked immutable for a year (web review r1, SEC-12): 404, never stored.
      const exists = opts.exists ?? ((path: string) => (dist ? existsSync(join(dist, path)) : true));
      server.middlewares.use((req: Req, res: Res, next: () => void) => {
        const path = (req.url ?? '/').split('?')[0] ?? '/';
        if (path.startsWith('/assets/') && !exists(path)) {
          for (const [name, value] of Object.entries(SECURITY_HEADERS)) res.setHeader(name, value);
          res.setHeader('Cache-Control', 'no-store');
          res.statusCode = 404;
          res.end?.('Not found');
          return;
        }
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
