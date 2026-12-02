import axe from 'axe-core';
import { expect } from 'vitest';

/** WCAG 2.2 AA rules (axe tags). Colour contrast cannot be measured in jsdom (no layout); Playwright's crawl covers it. */
const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];

export async function expectNoAxeViolations(el: Element): Promise<void> {
  const result = await axe.run(el, {
    runOnly: { type: 'tag', values: TAGS },
    rules: { 'color-contrast': { enabled: false } },
  });
  const found = result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`);
  expect(found).toEqual([]);
}
