// @vitest-environment node
/** Web review round 1 — SEC-8: the operator key never reaches the web build or the preview server. */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, test } from 'vitest';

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
    // The session token is read by curl from a header FILE, never put on a command line.
    expect(script).toMatch(/-H @"\$OP_AUTH"/);
    expect(script).not.toMatch(/Authorization: Bearer \$/);
  });
});

