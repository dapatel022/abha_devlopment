import type { ReactNode } from 'react';
import { SessionTimers } from '../auth/SessionTimers';
import { useSession } from '../auth/SessionProvider';
import { TEXT } from '../text/en';
import { useFocusOnNavigate } from '../ui/usePageTitle';

/** The frame for pages a signed-in person may use before choosing a membership (account, choose). */
export function PlainShell({ children }: { children: ReactNode }) {
  const { signOut } = useSession();
  useFocusOnNavigate();
  return (
    <>
      <SessionTimers />
      <a className="skip-link" href="#main">{TEXT.shell.skip}</a>
      <header className="app-header">
        <span className="app-name">{TEXT.appName}</span>
        <button type="button" onClick={() => { void signOut(); }}>{TEXT.shell.signOut}</button>
      </header>
      <main id="main" tabIndex={-1} className="narrow">{children}</main>
    </>
  );
}
