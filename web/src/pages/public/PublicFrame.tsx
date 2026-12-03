import type { ReactNode } from 'react';
import { TEXT } from '../../text/en';
import { usePageTitle } from '../../ui/usePageTitle';

/** The frame of the public link pages (no session): skip link, the network's name, the page in <main>. */
export function PublicFrame({ title, children }: { title: string; children: ReactNode }) {
  usePageTitle(title);
  return (
    <>
      <a className="skip-link" href="#main">{TEXT.shell.skip}</a>
      <header className="app-header"><span className="app-name">{TEXT.appName}</span></header>
      <main id="main" tabIndex={-1}>
        <section aria-labelledby="page-title">
          <h1 id="page-title">{title}</h1>
          {children}
        </section>
      </main>
    </>
  );
}

export function LinkDead() {
  return (
    <div role="alert" className="notice tone-warning">
      <h2>{TEXT.join.deadTitle}</h2>
      <p>{TEXT.join.deadBody}</p>
    </div>
  );
}
