import { useEffect } from 'react';
import { TEXT } from '../../text/en';
import { PlannedPage } from '../../ui/PlannedPage';

/**
 * Invite and key-claim links (built in task A8). Even before then, a token never stays in the address bar or the
 * history: it is replaced at once (the page that uses it, A8, keeps it in sessionStorage first).
 */
export default function PublicArea({ kind }: { kind: 'join' | 'claim-key' }) {
  useEffect(() => {
    if (window.location.pathname !== `/${kind}`) window.history.replaceState(null, '', `/${kind}`);
  }, [kind]);
  return (
    <>
      <a className="skip-link" href="#main">{TEXT.shell.skip}</a>
      <header className="app-header"><span className="app-name">{TEXT.appName}</span></header>
      <main id="main" tabIndex={-1}>
        <PlannedPage title={kind === 'join' ? TEXT.publicPages.join : TEXT.publicPages.claimKey} />
      </main>
    </>
  );
}
