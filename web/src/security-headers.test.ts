// @vitest-environment node
import { readFileSync } from 'node:fs';
import { describe, expect, test } from 'vitest';
import { API_TARGET, SECURITY_HEADERS, cacheControlFor } from './security-headers';
import { previewHeadersPlugin } from './preview-headers-plugin';
import viteConfig from '../vite.config';

const CSP = "default-src 'self'; script-src 'self'; style-src 'self'; " +
  "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-src 'none'; object-src 'none'; base-uri 'none'; " +
  "form-action 'self'; frame-ancestors 'none'";

describe('security headers', () => {
  test('csp_is_exactly_the_agreed_string', () => {
    // kills: any added source, 'unsafe-inline', a dropped directive
    expect(SECURITY_HEADERS['Content-Security-Policy']).toBe(CSP);
    expect(SECURITY_HEADERS['Cross-Origin-Opener-Policy']).toBe('same-origin');   // kills: COOP removed
    expect(SECURITY_HEADERS['Cross-Origin-Resource-Policy']).toBe('same-origin'); // kills: CORP removed
    expect(SECURITY_HEADERS['Referrer-Policy']).toBe('no-referrer');
    expect(SECURITY_HEADERS['X-Content-Type-Options']).toBe('nosniff');
    expect(SECURITY_HEADERS['Permissions-Policy']).toBe('geolocation=(self), camera=(), microphone=()');
    expect(Object.keys(SECURITY_HEADERS).sort()).toEqual([
      'Content-Security-Policy', 'Cross-Origin-Opener-Policy', 'Cross-Origin-Resource-Policy', 'Permissions-Policy',
      'Referrer-Policy', 'X-Content-Type-Options']);
    expect(Object.isFrozen(SECURITY_HEADERS)).toBe(true);
  });

  test('html_is_no_store_and_hashed_assets_immutable', () => {
    // kills: one Cache-Control for every path
    expect(cacheControlFor('/orders/123')).toBe('no-store');
    expect(cacheControlFor('/')).toBe('no-store');
    expect(cacheControlFor('/index.html')).toBe('no-store');
    expect(cacheControlFor('/assets/index-3f2a.js')).toBe('public, max-age=31536000, immutable');
    // kills: a prefix test without the slash (an /assetsX page would be cached for a year)
    expect(cacheControlFor('/assetsfoo')).toBe('no-store');
  });

  test('preview_plugin_sets_both_headers_per_path_and_leaves_the_api_alone', () => {
    const plugin = previewHeadersPlugin();
    const used: Array<(req: { url?: string }, res: { setHeader(k: string, v: string): void }, next: () => void) => void> = [];
    const server = { middlewares: { use: (fn: (typeof used)[number]) => { used.push(fn); } } };
    const hook = plugin.configurePreviewServer;
    expect(typeof hook).toBe('function');
    (hook as (s: unknown) => void)(server);
    expect(used).toHaveLength(1);
    const run = (url: string) => {
      const headers: Record<string, string> = {};
      let called = false;
      used[0]!({ url }, { setHeader: (k, v) => { headers[k] = v; } }, () => { called = true; });
      expect(called).toBe(true);
      return headers;
    };
    const page = run('/orders/x?y=1');
    expect(page['Cache-Control']).toBe('no-store');
    expect(page['Content-Security-Policy']).toBe(CSP);
    const asset = run('/assets/index-abc.js');
    expect(asset['Cache-Control']).toBe('public, max-age=31536000, immutable');
    expect(asset['Content-Security-Policy']).toBe(CSP);
    // The API sets its own headers (a report PDF carries CSP: sandbox): the preview never overwrites them.
    expect(run('/api/v1/auth/me')).toEqual({});
  });

  test('a_later_handler_cannot_weaken_the_headers', () => {
    // Found live: Vite's own HTML handler set `Cache-Control: no-cache` AFTER the plugin's no-store.
    // kills: setting the headers once without guarding them against later handlers.
    const plugin = previewHeadersPlugin();
    let mw: ((req: { url?: string }, res: unknown, next: () => void) => void) | undefined;
    (plugin.configurePreviewServer as (s: unknown) => void)({ middlewares: { use: (fn: typeof mw) => { mw = fn; } } });
    const headers: Record<string, string> = {};
    const res = { setHeader(k: string, v: string) { headers[k.toLowerCase()] = v; } };
    mw!({ url: '/orders/x' }, res, () => {});
    res.setHeader('Cache-Control', 'no-cache');
    res.setHeader('content-security-policy', "default-src *");
    res.setHeader('Content-Type', 'text/html');
    expect(headers['cache-control']).toBe('no-store');
    expect(headers['content-security-policy']).toBe(CSP);
    expect(headers['content-type']).toBe('text/html');
  });

  test('proxy_sends_api_to_the_local_api_only', () => {
    expect(API_TARGET).toBe('http://127.0.0.1:8300');
    for (const section of [viteConfig.server, viteConfig.preview]) {
      expect(section?.host).toBe('127.0.0.1');
      expect(section?.port).toBe(5173);
      expect(section?.strictPort).toBe(true);
      const proxy = section?.proxy as Record<string, { target: string; changeOrigin: boolean }>;
      expect(Object.keys(proxy)).toEqual(['/api']);
      expect(proxy['/api']).toMatchObject({ target: API_TARGET, changeOrigin: false });
    }
    const names = (viteConfig.plugins ?? []).flat().map((p) => (p && typeof p === 'object' && 'name' in p ? p.name : ''));
    expect(names).toContain('preview-security-headers');
    expect(viteConfig.build?.manifest).toBe(true);
    expect(viteConfig.build?.sourcemap ?? false).toBe(false);
  });

  test('index_html_has_viewport_without_maximum_scale_and_noscript', () => {
    const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
    expect(html).toMatch(/<html lang="en">/);
    expect(html).toMatch(/<meta charset="utf-8">/);
    expect(html).toContain('<meta name="viewport" content="width=device-width, initial-scale=1">');
    // kills: maximum-scale=1 / user-scalable=no (people must be able to zoom)
    expect(html).not.toMatch(/maximum-scale|user-scalable/);
    expect(html).toContain('<noscript>This service needs JavaScript. Please use an up-to-date Chrome, Safari, Firefox or Edge.</noscript>');
    // No inline script or style (the CSP would block them).
    expect(html).not.toMatch(/<script(?![^>]*\bsrc=)[^>]*>/);
    expect(html).not.toMatch(/<style|style="/);
  });

  test('a_missing_asset_is_never_cached_for_a_year', () => {
    // web review r1, SEC-12: an old chunk name after a redeploy must not get index.html marked immutable.
    const plugin = previewHeadersPlugin({ exists: (p) => p === '/assets/index-abc.js' });
    let mw: ((req: { url?: string }, res: unknown, next: () => void) => void) | undefined;
    (plugin.configurePreviewServer as (s: unknown) => void)({ middlewares: { use: (fn: typeof mw) => { mw = fn; } } });
    const answer = (url: string) => {
      const headers: Record<string, string> = {};
      let status = 200;
      let ended = false;
      let nexted = false;
      const res = { setHeader(k: string, v: string) { headers[k.toLowerCase()] = v; },
        set statusCode(v: number) { status = v; }, get statusCode() { return status; }, end() { ended = true; } };
      mw!({ url }, res, () => { nexted = true; });
      return { headers, status, ended, nexted };
    };
    const missing = answer('/assets/nope-123.js');
    expect(missing.headers['cache-control']).toBe('no-store');
    expect(missing.status).toBe(404);
    expect(missing.ended).toBe(true);
    expect(missing.nexted).toBe(false);
    const present = answer('/assets/index-abc.js');
    expect(present.headers['cache-control']).toBe('public, max-age=31536000, immutable');
    expect(present.nexted).toBe(true);
  });
});
