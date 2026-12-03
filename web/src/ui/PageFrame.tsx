import type { ReactNode } from 'react';
import { usePageTitle } from './usePageTitle';

/** A signed-in page's frame: one h1 the section is labelled by (focused after a page change), and the tab's title. */
export function PageFrame({ title, children }: { title: string; children: ReactNode }) {
  usePageTitle(title);
  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title" tabIndex={-1}>{title}</h1>
      {children}
    </section>
  );
}
