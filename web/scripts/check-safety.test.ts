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
  // Web review r1 (SEC-14): browser storage only in the three stores; api paths only through apiPath; href={…} only in
  // the PDF link.
  ['sessionStorage outside the token stores', 'pages/x/Page.tsx', 'sessionStorage.setItem("k", v);'],
  ['raw ${} in an api path', 'pages/x/Page.tsx', 'api("POST", `/api/v1/admin/billing/payments/${id}/reverse`);'],
  ['raw ${} in an api path', 'pages/x/Other.tsx', 'const base = `/api/v1/admin/members/${memberId}/doctors/${d.id}`;'],
  ['href={…} outside PdfLink or PhoneLink', 'pages/x/Page.tsx', 'export const X = () => <a href={url}>x</a>;'],
  // Plan WEB B10 (SEC-2): the invite / claim token only in a POST body.
  ['invite or claim token in a path', 'pages/x/Join.tsx', 'api("GET", apiPath`/api/v1/public/invites/${token}`);'],
  ['invite or claim token in a path', 'pages/x/Claim.tsx', 'apiPath`/api/v1/public/api-key-claims/${t}`'],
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
      'auth/session.ts': 'sessionStorage.setItem("ons.session", "{}");\nconst many = list.filter(Boolean);\n',
      'patient/linkTokens.ts': 'sessionStorage.getItem("onp.link");\n',
      'pages/public/linkToken.ts': 'sessionStorage.removeItem("oni.claim");\n',
      'pages/x/Page.tsx': 'api("POST", apiPath`/api/v1/admin/members/${id}/suspend`);\n',
      'ui/PdfLink.tsx': 'export const X = () => <a href={link.url} target="_blank" rel="noopener noreferrer">x</a>;\n',
      'ui/PhoneLink.tsx': 'export const X = () => <a href={`tel:${phone}`}>x</a>;\n',
      'c.ts': 'const company = 1; const anyway = 2;\n',
    });
    expect(out).toContain('0 problems');
    expect(status).toBe(0);
  });

  test('tests_and_test_helpers_are_not_scanned', () => {
    // Test files get only the fixture rule: the shipped-code rules (here localStorage) do not apply to them.
    const { status, out } = runOn({
      'a.test.tsx': 'expect(localStorage.length).toBe(0);\nconst r = json(200, { a: 1 } satisfies X);',
      'test/helper.ts': 'localStorage.clear();\nexport const r = json(200, { a: 1 });',
    });
    expect(out).toContain('0 problems');
    expect(status).toBe(0);
  });

  // Web review r1 (API-12): a fake API answer in a test file is typed with `satisfies`.
  test('untyped_api_fixture_in_a_test_file_is_refused_with_its_line', () => {
    const { status, out } = runOn({
      'a.test.tsx': "const ok = 1;\nserver.on('GET /x', () => json(200, { a: 1 }));\n",
      'b.test.ts': "const r = json(201, {\n  a: `x ${'}'}`, b: { c: '}' }, // }\n});\n",
      'c.test.ts': 'const r = json(200, { a: 1 }) satisfies X;\n',
    });
    expect(status).toBe(1);
    expect(out).toContain('a.test.tsx:2: untyped API fixture');
    expect(out).toContain('b.test.ts:1: untyped API fixture');
    expect(out).toContain('c.test.ts:1: untyped API fixture');   // `satisfies` on the Response, not the fixture
    expect(out).toContain('3 problems');
  });

  test('typed_or_non_literal_fixtures_and_refusals_pass', () => {
    const { status, out } = runOn({
      'a.test.tsx': [
        "server.on('GET /x', () => json(200, { a: 1 } satisfies X));",
        'const r = json(201, {',
        "  a: `x ${'}'}`, b: { c: '}' }, // }",
        "} satisfies Partial<Y>);",
        'const s = json(200, fixture());',
        "const t = json(404, { detail: { code: 'NOT_FOUND' } });",
        "const u = json(200, { a: 1 }\n  satisfies X);",
      ].join('\n'),
    });
    expect(out).toContain('0 problems');
    expect(status).toBe(0);
  });

  // Web review r2 (Z-4, UX2-4/UX2-18): Enter never sends clinical data — a <form> with onSubmit carries the Enter guard
  // (`onKeyDown={noImplicitSubmit}`) or an explicit allow-comment naming why (single-field search / code forms).
  test('a_form_with_on_submit_needs_the_enter_guard_or_an_allow_comment', () => {
    const { status, out } = runOn({
      'pages/x/Report.tsx': 'export const X = () => (\n  <form noValidate onSubmit={submit}>\n    <input />\n  </form>\n);\n',
      'pages/x/Multi.tsx': 'export const X = () => (\n  <form noValidate\n    onSubmit={submit} aria-label="x">\n  </form>\n);\n',
      'pages/x/Wrong.tsx': 'export const X = () => <form onSubmit={submit} onKeyDown={other}></form>;\n',
      'pages/x/Guarded.tsx': 'export const X = () => (\n  <form noValidate onSubmit={submit}\n    onKeyDown={noImplicitSubmit}>\n  </form>\n);\n',
      'pages/x/Search.tsx': 'export const X = () => (\n  // implicit-submit: allowed — one search field, Enter shows the list\n  <form onSubmit={show}>\n  </form>\n);\n',
      'pages/x/NoSubmit.tsx': 'export const X = () => <form aria-label="x"></form>;\n',
      'pages/x/BareComment.tsx': 'export const X = () => (\n  // implicit-submit: allowed\n  <form onSubmit={show}></form>\n);\n',
    });
    expect(status).toBe(1);
    expect(out).toContain('pages/x/Report.tsx:2: form without the Enter guard');
    expect(out).toContain('pages/x/Multi.tsx:2: form without the Enter guard');
    expect(out).toContain('pages/x/Wrong.tsx:1: form without the Enter guard');
    expect(out).toContain('pages/x/BareComment.tsx:3: form without the Enter guard');   // an allow-comment needs a reason
    expect(out).not.toContain('Guarded.tsx');
    expect(out).not.toContain('Search.tsx');
    expect(out).not.toContain('NoSubmit.tsx');
    expect(out).toContain('4 problems');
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
