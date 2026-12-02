// @vitest-environment node
import { spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, test } from 'vitest';

const SCRIPT = join(dirname(fileURLToPath(import.meta.url)), 'check-bundle.mjs');
const dirs: string[] = [];
afterEach(() => { for (const d of dirs.splice(0)) rmSync(d, { recursive: true, force: true }); });

/** A fake `dist/` with a Vite manifest. Random bytes do not compress, so N bytes stay ~N bytes gzipped. */
function dist(files: Record<string, number>, manifest: Record<string, unknown>) {
  const root = mkdtempSync(join(tmpdir(), 'bundle-'));
  dirs.push(root);
  for (const [name, size] of Object.entries(files)) {
    mkdirSync(dirname(join(root, name)), { recursive: true });
    writeFileSync(join(root, name), randomBytes(size).toString('base64').slice(0, size));
  }
  mkdirSync(join(root, '.vite'), { recursive: true });
  writeFileSync(join(root, '.vite', 'manifest.json'), JSON.stringify(manifest));
  return root;
}

const MANIFEST = {
  'index.html': { file: 'assets/index-a.js', isEntry: true, imports: ['_shared-b.js'], dynamicImports: ['src/areas/patient/PatientArea.tsx', 'src/areas/operator/OperatorArea.tsx'] },
  '_shared-b.js': { file: 'assets/shared-b.js' },
  'src/areas/patient/PatientArea.tsx': { file: 'assets/PatientArea-c.js', isDynamicEntry: true, imports: ['_shared-b.js', '_p-d.js'] },
  '_p-d.js': { file: 'assets/p-d.js' },
  'src/areas/operator/OperatorArea.tsx': { file: 'assets/OperatorArea-e.js', isDynamicEntry: true },
};

const run = (root: string) => {
  const r = spawnSync(process.execPath, [SCRIPT, root], { encoding: 'utf8' });
  return { status: r.status, out: `${r.stdout}${r.stderr}` };
};

// Each test starts a Node process: slow on a loaded host.
describe('check-bundle', { timeout: 60_000 }, () => {
  test('bundle_check_fails_when_the_patient_chunks_exceed_150_kb_gzip', () => {
    // 60 + 50 + 30 + 20 KB of incompressible text ≈ 120 KB gzip of base64 (base64 compresses to ~75 %) — so use more.
    const root = dist({ 'assets/index-a.js': 90_000, 'assets/shared-b.js': 60_000, 'assets/PatientArea-c.js': 40_000,
      'assets/p-d.js': 30_000, 'assets/OperatorArea-e.js': 10 }, MANIFEST);
    const { status, out } = run(root);
    expect(out).toMatch(/patient bundle: \d+(\.\d)? KB > 150 KB/);
    expect(status).toBe(1);
  });

  test('a_small_patient_bundle_passes_and_the_operator_chunk_is_not_counted', () => {
    const root = dist({ 'assets/index-a.js': 20_000, 'assets/shared-b.js': 10_000, 'assets/PatientArea-c.js': 5_000,
      'assets/p-d.js': 5_000, 'assets/OperatorArea-e.js': 400_000 }, MANIFEST);
    const { status, out } = run(root);
    expect(out).toMatch(/patient bundle: \d+(\.\d)? KB ≤ 150 KB/);
    expect(status).toBe(0);
  });

  test('shared_chunks_are_counted_once', () => {
    // shared-b is imported by both the entry and the patient chunk: 110 KB of it counted twice would exceed 150.
    const root = dist({ 'assets/index-a.js': 1_000, 'assets/shared-b.js': 110_000, 'assets/PatientArea-c.js': 1_000,
      'assets/p-d.js': 1_000, 'assets/OperatorArea-e.js': 10 }, MANIFEST);
    expect(run(root).status).toBe(0);
  });

  test('a_build_without_a_patient_chunk_fails', () => {
    const root = dist({ 'assets/index-a.js': 1_000 }, { 'index.html': { file: 'assets/index-a.js', isEntry: true } });
    const { status, out } = run(root);
    expect(out).toContain('no patient chunk');
    expect(status).toBe(1);
  });
});
