// @vitest-environment node
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, test } from 'vitest';

const SCRIPT = join(dirname(fileURLToPath(import.meta.url)), 'check-safety.mjs');
const dirs: string[] = [];
afterEach(() => { for (const d of dirs.splice(0)) rmSync(d, { recursive: true, force: true }); });

function runOn(files: Record<string, string>) {
  const root = mkdtempSync(join(tmpdir(), 'safety-'));
  dirs.push(root);
  for (const [name, body] of Object.entries(files)) {
    mkdirSync(dirname(join(root, name)), { recursive: true });
    writeFileSync(join(root, name), body);
  }
  const r = spawnSync(process.execPath, [SCRIPT, root], { encoding: 'utf8' });
  return { status: r.status, out: `${r.stdout}${r.stderr}` };
}

// Each forbidden pattern, in a file that is otherwise clean. [rule name, file, content]
const CASES: Array<[string, string, string]> = [
  ['localStorage', 'a.ts', 'localStorage.setItem("k", "v");'],
  ['indexedDB', 'a.ts', 'const db = indexedDB.open("x");'],
  ['document.cookie', 'a.ts', 'const c = document.cookie;'],
  ['innerHTML', 'a.ts', 'el.innerHTML = s;'],
  ['dangerouslySetInnerHTML', 'a.tsx', 'export const X = () => <div dangerouslySetInnerHTML={{ __html: s }} />;'],
  ['console', 'a.ts', 'console.log(order);'],
  ['console', 'b.ts', 'console.error("x");'],
  ['iframe', 'a.tsx', 'export const X = () => <iframe src="/x" />;'],
  ['any type', 'a.ts', 'let x: any = 1;'],
  ['any type', 'b.ts', 'const y = z as any;'],
  ['window.open', 'a.ts', 'window.open(url);'],
  ['eval', 'a.ts', 'eval(code);'],
  ['new Function', 'a.ts', 'const f = new Function("return 1");'],
  ['target _blank without rel', 'a.tsx', 'export const X = () => <a href="/x" target="_blank">x</a>;'],
  ['target _blank without rel', 'b.tsx', 'export const X = () => <a href="/x" target="_blank" rel="noopener">x</a>;'],
  ['client reorder of lab rows', 'pages/clinic/LabPicker.tsx', 'const r = rows.sort((a, b) => a.km - b.km);'],
  ['client reorder of lab rows', 'pages/clinic/LabPicker.tsx', 'const r = rows.filter((x) => x.ok);'],
  ['client reorder of lab rows', 'pages/patient/PatientLabs.tsx', 'const r = rows.slice(0, 5);'],
  ['client reorder of lab rows', 'pages/patient/PatientLabs.tsx', 'const r = rows.toSorted(cmp);'],
];

// Each test starts a Node process: slow on a loaded host.
describe('check-safety', { timeout: 60_000 }, () => {
  test.each(CASES)('safety_check_refuses_each_forbidden_pattern: %s in %s', (rule, file, body) => {
    const { status, out } = runOn({ [file]: body, 'clean.ts': 'export const ok = 1;\n' });
    expect(status).toBe(1);
    expect(out).toContain(file);
    expect(out).toContain(rule);
    expect(out).not.toContain('clean.ts');
  });

  test('a_clean_tree_passes', () => {
    const { status, out } = runOn({
      'a.tsx': 'export const X = () => <a href="/x" target="_blank" rel="noopener noreferrer">x</a>;\n',
      'b.ts': 'sessionStorage.setItem("ons.session", "{}");\nconst many = list.filter(Boolean);\n',
      'c.ts': 'const company = 1; const anyway = 2;\n',
    });
    expect(out).toContain('0 problems');
    expect(status).toBe(0);
  });

  test('tests_and_test_helpers_are_not_scanned', () => {
    const { status } = runOn({
      'a.test.tsx': 'expect(localStorage.length).toBe(0);',
      'test/helper.ts': 'localStorage.clear();',
    });
    expect(status).toBe(0);
  });

  test('every_problem_is_listed_with_its_line', () => {
    const { status, out } = runOn({ 'x.ts': 'const a = 1;\nconsole.log(a);\nlocalStorage.clear();\n' });
    expect(status).toBe(1);
    expect(out).toContain('x.ts:2');
    expect(out).toContain('x.ts:3');
    expect(out).toContain('2 problems');
  });

  test('a_missing_folder_is_an_error_not_a_pass', () => {
    const r = spawnSync(process.execPath, [SCRIPT, join(tmpdir(), 'no-such-folder-safety-x')], { encoding: 'utf8' });
    expect(r.status).toBe(2);
  });
});
