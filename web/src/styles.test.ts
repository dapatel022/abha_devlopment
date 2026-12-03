// @vitest-environment node
/** Web review round 1 — Y-9 / UX-5 / UX-28: every class name the pages use is defined in the stylesheet. */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, test } from 'vitest';

const SRC = new URL('.', import.meta.url).pathname;

function* sources(dir: string): Generator<string> {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) { if (name !== 'test') yield* sources(path); continue; }
    if (/\.tsx$/.test(name) && !/\.test\.tsx$/.test(name)) yield path;
  }
}

/** Class names written as text in className="…", className={'…'}, className={`…${x}…`} and `cond ? 'a' : 'b'`. */
export function usedClasses(text: string): Set<string> {
  const used = new Set<string>();
  const add = (chunk: string) => {
    for (const c of chunk.split(/\s+/)) if (c && /^[A-Za-z][\w-]*$/.test(c) && !c.endsWith('-')) used.add(c);
  };
  for (const m of text.matchAll(/className="([^"]*)"/g)) add(m[1] ?? '');
  for (const m of text.matchAll(/className=\{`([^`]*)`\}/g)) add((m[1] ?? '').replace(/\$\{[^}]*\}/g, ' '));
  for (const m of text.matchAll(/className=\{([^{}`]*)\}/g)) {
    for (const s of (m[1] ?? '').matchAll(/'([^']*)'|"([^"]*)"/g)) add(s[1] ?? s[2] ?? '');
  }
  return used;
}

export function definedClasses(css: string): Set<string> {
  const withoutBlocks = css.replace(/\{[^{}]*\}/g, "{}");
  return new Set([...withoutBlocks.matchAll(/\.([A-Za-z][\w-]*)/g)].map((m) => m[1] ?? ''));
}

describe('styles', () => {
  test('every_class_name_used_is_defined', () => {
    const defined = definedClasses(readFileSync(join(SRC, 'styles.css'), 'utf8'));
    const missing: string[] = [];
    for (const path of sources(SRC)) {
      for (const c of usedClasses(readFileSync(path, 'utf8'))) {
        if (!defined.has(c)) missing.push(`${path.slice(SRC.length)}: ${c}`);
      }
    }
    expect(missing).toEqual([]);
  });

  test('the_scanner_sees_each_way_of_writing_a_class', () => {
    expect([...usedClasses('<p className="notice tone-info" /> <a className={x ? \'button primary\' : "y"} />'
      + ' <b className={`badge tone-${t}`} />')].sort())
      .toEqual(['badge', 'button', 'notice', 'primary', 'tone-info', 'y'].sort());
    expect(definedClasses('.a, .b:hover > .c { color: red } @media (x) { .d { } }')).toEqual(new Set(['a', 'b', 'c', 'd']));
  });
});
