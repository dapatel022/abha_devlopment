import { defineConfig, devices } from '@playwright/test';

/**
 * Journeys against the real API and worker (scripts/verify/web-e2e.sh starts them and the build). Traces, videos and
 * screenshots are OFF: they would store patient data on disk. The INSTALLED Google Chrome is used (`channel:
 * 'chrome'`); no browser is downloaded (ruling W-15). One worker: the journeys share one live world.
 */
const PREVIEW_LOG = process.env.PREVIEW_LOG ?? 'preview.log';
/** The phone journeys: `mobile.spec.ts` itself and any `<name>.mobile.spec.ts`. */
const MOBILE = /(^|[\\/.])mobile\.spec\.ts$/;

export default defineConfig({
  testDir: 'e2e',
  // A failure writes a page snapshot (error-context.md) that can hold patient data: web-e2e.sh points this at its
  // private folder, deleted on exit.
  outputDir: process.env.PW_OUTPUT_DIR ?? 'test-results',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 240_000,
  expect: { timeout: 15_000 },
  reporter: [['list']],
  use: {
    baseURL: 'http://127.0.0.1:5173',
    channel: 'chrome',
    headless: true,
    trace: 'off',
    video: 'off',
    screenshot: 'off',
    serviceWorkers: 'block',
  },
  projects: [
    // The ABDM journey (plan D1) needs the FAKE gateway: only `web-e2e.sh --abdm` starts it (and sets E2E_FAKE_ABDM).
    { name: 'main', testIgnore: process.env.E2E_FAKE_ABDM ? [MOBILE] : [MOBILE, /(^|[\\/])abdm\.spec\.ts$/],
      use: { ...devices['Desktop Chrome'], channel: 'chrome' } },
    // Phones (plan D1): 360×640 journeys — e2e/mobile.spec.ts and any *.mobile.spec.ts.
    { name: 'mobile', testMatch: MOBILE,
      use: { ...devices['Pixel 5'], viewport: { width: 360, height: 640 }, channel: 'chrome' } },
  ],
  webServer: {
    // The built app (npm run build first), its output kept for the leak scan of web-e2e.sh.
    // The operator key (in this runner's environment for the journeys' API calls) never reaches the preview server
    // (web review r1, SEC-8).
    command: `env -u OPERATOR_KEY npm run preview >> "${PREVIEW_LOG}" 2>&1`,
    url: 'http://127.0.0.1:5173/sign-in',
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
