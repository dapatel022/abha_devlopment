// @vitest-environment node
/** Web review round 1 — SEC-6 (token shapes onps_/whsec_) and SEC-7 (secrets never on a command line). */
import { spawnSync } from 'node:child_process';
import { chmodSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, test } from 'vitest';

// LEAK_SCAN_SCRIPT: run the same checks against another scan (the RED run used the old inline scan of web-e2e.sh).
const SCRIPT = process.env.LEAK_SCAN_SCRIPT
  ?? join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'scripts', 'verify', 'web-leak-scan.sh');
const dirs: string[] = [];
afterEach(() => { for (const d of dirs.splice(0)) rmSync(d, { recursive: true, force: true }); });

function scan(secrets: string[], log: string, env: Record<string, string> = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'leak-'));
  dirs.push(dir);
  writeFileSync(join(dir, 'secrets'), `${secrets.join('\n')}\n`, { mode: 0o600 });
  writeFileSync(join(dir, 'api.log'), log);
  const r = spawnSync('bash', [SCRIPT, join(dir, 'secrets'), join(dir, 'api.log')], { encoding: 'utf8',
    env: { ...process.env, ...env } });
  return { status: r.status, out: `${r.stdout}${r.stderr}`, dir };
}

describe('the e2e leak scan', { timeout: 60_000 }, () => {
  test.each([
    ['a patient session token', 'X-Patient-Token: onps_AAAAAAAAAAAAAAAAAAAAAAAA'],
    ['a webhook secret', 'secret=whsec_SecretShownOnce_ZZZ_value'],
    ['an invite token', 'GET /join/oni_AAAAAAAAAAAAAAAAAAAAAAAA'],
    ['a patient link', 'peek onp_AAAAAAAAAAAAAAAAAAAAAAAA'],
  ])('reports %s', (_what, line) => {
    // kills: the old pattern (oni|ons|onk|onp|onf)_ — onps_ and whsec_ slipped through (SEC-6).
    const r = scan(['Meera Iyer'], `INFO ok\n${line}\n`);
    expect(r.status).toBe(1);
    expect(r.out).toContain('token-shaped');
    expect(r.out).not.toContain(line.split(' ').pop()!);   // never prints what it found
  });

  test('reports a run secret and says nothing of it', () => {
    const r = scan(['9812340401', 'Meera Iyer'], 'INFO patient Meera Iyer arrived\n');
    expect(r.status).toBe(1);
    expect(r.out).toContain('1 leaks');
    expect(r.out).not.toContain('Meera');
  });

  test('a clean log passes', () => {
    const r = scan(['9812340401', 'Meera Iyer', ''], 'INFO GET /api/v1/orders 200\n');
    expect(r.status).toBe(0);
    expect(r.out.trim().split('\n').pop()).toBe('0 leaks');
  });

  test('no_secret_ever_reaches_a_command_line', () => {
    // A recorder named grep, first on PATH, writes every argument list it gets, then runs the real grep.
    const dir = mkdtempSync(join(tmpdir(), 'leak-bin-'));
    dirs.push(dir);
    const record = join(dir, 'argv.log');
    const realGrep = spawnSync('bash', ['-c', 'command -v grep'], { encoding: 'utf8' }).stdout.trim();
    writeFileSync(join(dir, 'grep'), `#!/usr/bin/env bash\nprintf '%s\\n' "$*" >> '${record}'\nexec '${realGrep}' "$@"\n`);
    chmodSync(join(dir, 'grep'), 0o755);
    const secrets = ['9812340401', 'Meera Iyer', 'onk_live_TopSecretKey_123'];
    scan(secrets, 'INFO nothing\n', { PATH: `${dir}:${process.env.PATH ?? ''}` });
    const argv = readFileSync(record, 'utf8');
    expect(argv.length).toBeGreaterThan(0);
    // kills: grep -qF -- "$secret" (each secret on argv, visible in `ps`).
    for (const s of secrets) expect(argv).not.toContain(s);
  });
});
