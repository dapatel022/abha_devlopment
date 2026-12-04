#!/usr/bin/env node
// Refuses code patterns that would leak patient data, run injected code, or re-order labs on the client.
// Usage: node scripts/check-safety.mjs <folder>   → exit 0 (clean), 1 (problems listed), 2 (bad usage).
// Test files (*.test.*) get one rule only (`untyped API fixture`); test helpers (any `test/` folder) are not scanned;
// `.d.ts` files hold no code.
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { basename, join, relative, sep } from 'node:path';

/** [rule name, pattern] — matched per line. */
const LINE_RULES = [
  ['localStorage', /\blocalStorage\b/],
  ['indexedDB', /\bindexedDB\b/],
  ['document.cookie', /\bdocument\s*\.\s*cookie\b/],
  ['innerHTML', /\.\s*(innerHTML|outerHTML)\b|\binsertAdjacentHTML\b/],
  ['dangerouslySetInnerHTML', /\bdangerouslySetInnerHTML\b/],
  ['console', /\bconsole\s*\./],
  ['iframe', /<iframe\b/i],
  // A type annotation or cast to `any` — not English text such as "Note: any lab" (a word follows).
  ['any type', /:\s*any\b(?!\s+[A-Za-z])|\bas\s+any\b(?!\s+[A-Za-z])|<any>/],
  ['window.open', /\bwindow\s*\.\s*open\s*\(/],
  ['eval', /(^|[^.\w$])eval\s*\(/],
  ['new Function', /\bnew\s+Function\s*\(/],
  // Plan WEB B10 (SEC-2): an invite or key-claim token goes only in a POST body (`/public/invites/peek|complete`,
  // `/public/api-key-claims/peek|collect`), never in a path the proxy would log.
  ['invite or claim token in a path', /\/api\/v1\/public\/(invites|api-key-claims)\/\$\{/],
];

/** Web review r1 (SEC-14): browser storage only in the token stores (each holds tokens and times only). */
const STORAGE_FILES = new Set(['auth/session.ts', 'patient/linkTokens.ts', 'pages/public/linkToken.ts',
  'pages/public/linkAddress.ts']);
const STORAGE_RULE = ['sessionStorage outside the token stores', /\bsessionStorage\b/];
/** Web review r1 (SEC-1, SEC-14): a value inside an API path only through apiPath`…` (src/api/path.ts). */
const RAW_PATH_RULE = ['raw ${} in an api path', /(?<!apiPath)`\/api\/v1\/[^`]*\$\{(?!string\})/];
/** Web review r1 (SEC-14): a computed link target only in the PDF link and the phone link (each checks its value's
 *  shape first — r2 Z-5 added PhoneLink's `tel:` link). */
const HREF_FILES = new Set(['PdfLink.tsx', 'PhoneLink.tsx']);
const HREF_RULE = ['href={…} outside PdfLink or PhoneLink', /\bhref=\{/];

/** Files that render lab rows: the server's order is final (plan W-8, design §5). */
const LAB_ROW_FILES = new Set(['LabPicker.tsx', 'PatientLabs.tsx']);
const LAB_ROW_RULE = ['client reorder of lab rows', /\.\s*(sort|toSorted|filter|slice|reverse|toReversed)\s*\(/];

/** Web review r1 (API-12): a fake API answer in a test is typed — `json(2xx, { … } satisfies <Type>)` — so a fixture
 *  cannot carry a shape the API never sends, or miss a field it always sends, while `tsc` stays green. */
const FIXTURE_RULE = 'untyped API fixture';
const FIXTURE_CALL = /\bjson\(\s*2\d\d\s*,\s*\{/g;

const BLANK = /target\s*=\s*(?:"_blank"|'_blank'|\{\s*["'`]_blank["'`]\s*\})/g;
const SAFE_REL = /\brel\s*=\s*(?:"noopener noreferrer"|\{\s*["'`]noopener noreferrer["'`]\s*\})/;

function lineOf(text, index) {
  return text.slice(0, index).split('\n').length;
}

/** Every `target="_blank"` needs rel="noopener noreferrer" inside the same tag. */
function blankTargets(text) {
  const found = [];
  for (const m of text.matchAll(BLANK)) {
    const start = text.lastIndexOf('<', m.index);
    let end = text.indexOf('<', m.index);
    if (end === -1) end = text.length;
    const tag = text.slice(start === -1 ? 0 : start, end);
    if (!SAFE_REL.test(tag)) found.push(lineOf(text, m.index));
  }
  return found;
}

/** Index of the `}` that closes the `{` at `open`, skipping strings, template literals (with their `${…}`) and
 *  comments; -1 when it never closes. */
function closingBrace(text, open) {
  const stack = ['{'];
  let i = open + 1;
  while (i < text.length) {
    const c = text[i];
    if (stack[stack.length - 1] === '`') {
      if (c === '\\') i += 2;
      else if (c === '`') { stack.pop(); i += 1; }
      else if (c === '$' && text[i + 1] === '{') { stack.push('{'); i += 2; }
      else i += 1;
      continue;
    }
    if (c === '/' && text[i + 1] === '/') { const nl = text.indexOf('\n', i); i = nl === -1 ? text.length : nl; continue; }
    if (c === '/' && text[i + 1] === '*') { const end = text.indexOf('*/', i + 2); i = end === -1 ? text.length : end + 2; continue; }
    if (c === "'" || c === '"') {
      let j = i + 1;
      while (j < text.length && text[j] !== c && text[j] !== '\n') j += text[j] === '\\' ? 2 : 1;
      i = j + 1;
      continue;
    }
    if (c === '`' || c === '{') stack.push(c);
    else if (c === '}') { stack.pop(); if (stack.length === 0) return i; }
    i += 1;
  }
  return -1;
}

/** Lines of `json(2xx, {` whose object literal is not followed by `satisfies`. */
function untypedFixtures(text) {
  const found = [];
  for (const m of text.matchAll(FIXTURE_CALL)) {
    const close = closingBrace(text, m.index + m[0].length - 1);
    if (close === -1 || !/^\s*satisfies\b/.test(text.slice(close + 1))) found.push(lineOf(text, m.index));
  }
  return found;
}

/** Web review r2 (Z-4): Enter never sends clinical data. Every `<form …>` tag with `onSubmit` carries
 *  `onKeyDown={noImplicitSubmit}` (src/ui/form.ts), unless the line right above the tag says
 *  `implicit-submit: allowed — <why>` (single-field search or code forms, where Enter is what a person expects). */
const FORM_RULE = 'form without the Enter guard';
const ALLOW_IMPLICIT = /implicit-submit:\s*allowed\s*[—-]+\s*\S/;

function unguardedForms(text) {
  const found = [];
  for (const m of text.matchAll(/<form\b/g)) {
    // The tag runs to the first `>` outside braces (attribute values hold arrow functions).
    let depth = 0;
    let end = m.index + 5;
    for (; end < text.length; end += 1) {
      const c = text[end];
      if (c === '{') depth += 1;
      else if (c === '}') depth -= 1;
      else if (c === '>' && depth === 0 && text[end - 1] !== '=') break;
    }
    const tag = text.slice(m.index, end);
    if (!/\bonSubmit=/.test(tag) || /\bonKeyDown=\{noImplicitSubmit\}/.test(tag)) continue;
    const before = text.slice(0, m.index).split('\n');
    const above = `${before[before.length - 2] ?? ''}\n${before[before.length - 1] ?? ''}`;
    if (ALLOW_IMPLICIT.test(above)) continue;
    found.push(lineOf(text, m.index));
  }
  return found;
}

function* files(dir) {
  for (const name of readdirSync(dir).sort()) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      if (name === 'test' || name === 'node_modules') continue;
      yield* files(path);
    } else if (/\.(ts|tsx|js|jsx|mjs)$/.test(name) && !name.endsWith('.d.ts')) {
      yield path;
    }
  }
}

export function check(root) {
  const problems = [];
  let count = 0;
  for (const path of files(root)) {
    count += 1;
    const rel = relative(root, path).split(sep).join('/');
    const text = readFileSync(path, 'utf8');
    if (/\.test\.[jt]sx?$/.test(path)) {
      // A test file: only its fake API answers are checked (the other rules are about shipped code).
      for (const line of untypedFixtures(text)) problems.push(`${rel}:${line}: ${FIXTURE_RULE}`);
      continue;
    }
    const rules = [...LINE_RULES, RAW_PATH_RULE];
    if (LAB_ROW_FILES.has(basename(path))) rules.push(LAB_ROW_RULE);
    if (!STORAGE_FILES.has(rel)) rules.push(STORAGE_RULE);
    if (!HREF_FILES.has(basename(path))) rules.push(HREF_RULE);
    text.split('\n').forEach((line, i) => {
      for (const [rule, pattern] of rules) if (pattern.test(line)) problems.push(`${rel}:${i + 1}: ${rule}`);
    });
    for (const line of blankTargets(text)) problems.push(`${rel}:${line}: target _blank without rel="noopener noreferrer"`);
    for (const line of unguardedForms(text)) problems.push(`${rel}:${line}: ${FORM_RULE}`);
  }
  return { problems, count };
}

const root = process.argv[2];
if (!root || !existsSync(root) || !statSync(root).isDirectory()) {
  process.stderr.write('usage: check-safety.mjs <existing folder>\n');
  process.exit(2);
}
const { problems, count } = check(root);
for (const p of problems) process.stdout.write(`${p}\n`);
process.stdout.write(`check-safety: ${problems.length} problems in ${count} files\n`);
process.exit(problems.length ? 1 : 0);
