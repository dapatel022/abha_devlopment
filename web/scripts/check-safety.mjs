#!/usr/bin/env node
// Refuses code patterns that would leak patient data, run injected code, or re-order labs on the client.
// Usage: node scripts/check-safety.mjs <folder>   → exit 0 (clean), 1 (problems listed), 2 (bad usage).
// Test files (*.test.*) and test helpers (any `test/` folder) are not scanned; `.d.ts` files hold no code.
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
];

/** Files that render lab rows: the server's order is final (plan W-8, design §5). */
const LAB_ROW_FILES = new Set(['LabPicker.tsx', 'PatientLabs.tsx']);
const LAB_ROW_RULE = ['client reorder of lab rows', /\.\s*(sort|toSorted|filter|slice|reverse|toReversed)\s*\(/];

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

function* files(dir) {
  for (const name of readdirSync(dir).sort()) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      if (name === 'test' || name === 'node_modules') continue;
      yield* files(path);
    } else if (/\.(ts|tsx|js|jsx|mjs)$/.test(name) && !/\.test\.[jt]sx?$/.test(name) && !name.endsWith('.d.ts')) {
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
    const rules = LAB_ROW_FILES.has(basename(path)) ? [...LINE_RULES, LAB_ROW_RULE] : LINE_RULES;
    text.split('\n').forEach((line, i) => {
      for (const [rule, pattern] of rules) if (pattern.test(line)) problems.push(`${rel}:${i + 1}: ${rule}`);
    });
    for (const line of blankTargets(text)) problems.push(`${rel}:${line}: target _blank without rel="noopener noreferrer"`);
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
