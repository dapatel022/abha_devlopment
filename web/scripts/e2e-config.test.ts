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
});
