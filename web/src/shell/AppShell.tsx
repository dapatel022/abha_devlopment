import { Fragment } from 'react';
import { Link, Outlet } from 'react-router';
import { useMembershipRedirect } from '../auth/RequireMembership';
import { SessionTimers } from '../auth/SessionTimers';
import { useSession } from '../auth/SessionProvider';
import { ROLE_TEXT } from '../text/roles';
import { TEXT } from '../text/en';
import { useFocusOnNavigate } from '../ui/usePageTitle';
import { AlertBanner } from './AlertBanner';
import { CriticalOpenContext, useCriticalOpenRegistry } from './criticalOpen';
import { MemberStatusBanner } from './MemberStatusBanner';
import { Nav } from './Nav';

/** The signed-in frame: skip link, header (who and for which member), the role's menu, and the page in <main>. */
export function AppShell() {
  const { membership, role, signOut } = useSession();
  const redirect = useMembershipRedirect();
  const [criticalOpen, reportCriticalOpen] = useCriticalOpenRegistry();
  useFocusOnNavigate();
  if (redirect) return <>{redirect}</>;
  return (
    <CriticalOpenContext.Provider value={reportCriticalOpen}>
      <SessionTimers criticalOpen={criticalOpen} />
      <a className="skip-link" href="#main">{TEXT.shell.skip}</a>
      <header className="app-header">
        <span className="app-name">{TEXT.appName}</span>
        <span className="acting-as">
          <span dir="auto">{membership?.legal_name ?? TEXT.shell.networkOperator}</span>
          {role ? <span className="muted"> · {ROLE_TEXT[role]}</span> : null}
        </span>
        <Link to="/account">{TEXT.shell.account}</Link>
        <button type="button" onClick={() => { void signOut(); }}>{TEXT.shell.signOut}</button>
      </header>
      {role ? <Nav role={role} /> : null}
      <main id="main" tabIndex={-1}>
        <Fragment key={membership?.id}>
          {membership && role !== 'OPERATOR' ? <MemberStatusBanner kind={membership.member_kind ?? null} /> : null}
          {/* Plan WEB C2: background counts (B3) for the member acted for — keyed with it, so a switch starts afresh. */}
          {membership && role !== 'OPERATOR' ? <AlertBanner kind={membership.member_kind ?? null} /> : null}
          <Outlet />
        </Fragment>
      </main>
    </CriticalOpenContext.Provider>
  );
}
