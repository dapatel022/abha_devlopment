import type { ReactNode } from 'react';

/** A signed-in page's frame: one h1 the section is labelled by. */
export function PageFrame({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title">{title}</h1>
      {children}
    </section>
  );
}
