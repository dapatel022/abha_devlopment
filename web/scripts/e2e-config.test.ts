// @vitest-environment node
/** Web review round 1 — SEC-8: the operator key never reaches the web build or the preview server. */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, test, vi } from 'vitest';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');

describe('the e2e harness keeps the operator key to itself', () => {
  test('build_and_preview_run_without_the_operator_key', () => {
    const script = readFileSync(join(WEB, '..', 'scripts', 'verify', 'web-e2e.sh'), 'utf8');
    expect(script).toMatch(/env -u OPERATOR_KEY npm run build/);
    // The built files are checked for the key, read by grep from a here-string (never from a command line).
    expect(script).toMatch(/grep -rqFf <\(printf '%s\\n' "\$OPERATOR_KEY"\) "\$WEB\/dist"/);
    expect(script).not.toMatch(/grep -qF -- "\$secret"/);
    const config = readFileSync(join(WEB, 'playwright.config.ts'), 'utf8');
    expect(config).toMatch(/command: `env -u OPERATOR_KEY npm run preview/);
  });

  test('the_run_creates_one_operator_person_and_always_deactivates_it', () => {
    // Plan WEB C4 (backend B6): one operator person per run, its id read as the owner right after creation, its one
    // session handed over in a private file (never argv), and deactivated in the normal path AND the exit trap.
    const script = readFileSync(join(WEB, '..', 'scripts', 'verify', 'web-e2e.sh'), 'utf8');
    expect(script).toMatch(/app\.cli create-operator-user/);
    expect(script).toMatch(/OP_USER_ID="\$\(owner_sql "SELECT id FROM users WHERE full_name = /);
    expect(script).toMatch(/app\.cli deactivate-operator-user \\\n\s+--user-id "\$OP_USER_ID"/);
    expect(script).toMatch(/cleanup\(\) \{ retire_operator_user; stop_backend;/);
    expect(script).toMatch(/RESULT=\$\?\nretire_operator_user \|\| RESULT=1/);
    expect(script).toMatch(/E2E_OPERATOR_SESSION_FILE="\$OP_SESSION_FILE"/);
    // The CLI's operator membership is PENDING until its person accepts it (`create-operator-user`: active=False —
    // the CLI proved nothing about the phone; sign-in never accepts): the run accepts it with the person's own session
    // (found by the D1 live run: "no single OPERATOR membership").
    expect(script).toMatch(/\/api\/v1\/auth\/pending-memberships\/\$OP_PENDING_ID\/accept/);
    // The session token is read by curl from a header FILE, never put on a command line.
    expect(script).toMatch(/-H @"\$OP_AUTH"/);
    expect(script).not.toMatch(/Authorization: Bearer \$/);
  });

  test('the_abdm_mode_starts_the_fake_gateway_and_never_names_a_real_abdm_host', () => {
    // Plan WEB D1 Step 1: `--abdm` runs the ABDM journey against the FAKE gateway only (tests/fake_abdm, 127.0.0.1).
    const script = readFileSync(join(WEB, '..', 'scripts', 'verify', 'web-e2e.sh'), 'utf8');
    expect(script).not.toMatch(/abdm\.gov\.in/);
    expect(script).toMatch(/-m tests\.fake_abdm\.server --port "\$FAKE_PORT"/);
    expect(script).toMatch(/ABDM_GATEWAY_BASE_URL="\$FAKE" ABDM_ABHA_BASE_URL="\$FAKE"/);
    expect(script).toMatch(/FAKE="http:\/\/127\.0\.0\.1:\$FAKE_PORT"/);
    // The fake's client secret is random per run and recorded for the leak scan; the fake's log is scanned too.
    expect(script).toMatch(/remember_secret "\$\(cat "\$WORK\/fake-secret"\)"/);
    expect(script).toMatch(/web-leak-scan\.sh" "\$SECRETS" "\$API_LOG" "\$WORKER_LOG" "\$PREVIEW_LOG" \$\{FAKE_LOG:\+"\$FAKE_LOG"\}/);
  });

  test('the_mobile_and_abdm_journeys_run_in_their_own_projects', async () => {
    // Plan WEB D1 Step 4/1: e2e/mobile.spec.ts is the `mobile` project's; e2e/abdm.spec.ts runs only with the fake.
    const saved = process.env.E2E_FAKE_ABDM;
    const load = async () => { vi.resetModules(); return (await import('../playwright.config')).default as {
      projects: Array<{ name: string; testMatch?: RegExp | RegExp[]; testIgnore?: RegExp | RegExp[] }> }; };
    const matches = (p: RegExp | RegExp[] | undefined, file: string) => [p ?? []].flat().some((r) => r.test(file));
    try {
      delete process.env.E2E_FAKE_ABDM;
      let config = await load();
      const main = config.projects.find((p) => p.name === 'main')!;
      const mobile = config.projects.find((p) => p.name === 'mobile')!;
      expect(matches(main.testIgnore, 'e2e/mobile.spec.ts')).toBe(true);
      expect(matches(mobile.testMatch, 'e2e/mobile.spec.ts')).toBe(true);
      expect(matches(mobile.testMatch, 'e2e/patient-choice.spec.ts')).toBe(false);
      expect(matches(main.testIgnore, 'e2e/abdm.spec.ts')).toBe(true);
      expect(matches(main.testIgnore, 'e2e/results.spec.ts')).toBe(false);
      process.env.E2E_FAKE_ABDM = 'http://127.0.0.1:8350';
      config = await load();
      expect(matches(config.projects.find((p) => p.name === 'main')!.testIgnore, 'e2e/abdm.spec.ts')).toBe(false);
    } finally {
      if (saved === undefined) delete process.env.E2E_FAKE_ABDM; else process.env.E2E_FAKE_ABDM = saved;
    }
    const script = readFileSync(join(WEB, '..', 'scripts', 'verify', 'web-e2e.sh'), 'utf8');
    expect(script).toMatch(/--project=main --project=mobile/);
  });
});
