import { Fragment, type ReactNode } from 'react';
import { Link, Navigate, useLocation } from 'react-router';
import { TEXT } from '../text/en';
import { homeFor, type Role } from './roles';
import { useSession } from './SessionProvider';

export function Checking() {
  return <main id="main" tabIndex={-1}><p role="status" className="muted">{TEXT.state.loading}</p></main>;
}

export function Unreachable() {
  const { retry } = useSession();
  return (
    <main id="main" tabIndex={-1}>
      <div role="alert" className="notice tone-warning">
        <p>{TEXT.state.network}</p>
        <button type="button" onClick={retry}>{TEXT.state.retry}</button>
      </div>
    </main>
  );
}

/** `next=<this page>` for the sign-in page, plus `why=idle` when the app itself signed this tab out (Y-11), or
 *  `why=ended` when the server ended the session (plan WEB C2, B4). */
export function useNextParam(): string {
  const location = useLocation();
  const { endedBy } = useSession();
  const next = encodeURIComponent(`${location.pathname}${location.search}`);
  if (endedBy === 'idle') return `${next}&why=idle`;
  return endedBy === 'server' ? `${next}&why=ended` : next;
}

/** A signed-in person, whatever membership (the account page, choosing a membership). */
export function RequireSession({ children }: { children: ReactNode }) {
  const { status } = useSession();
  const next = useNextParam();
  if (status === 'checking') return <Checking />;
  if (status === 'unreachable') return <Unreachable />;
  if (status === 'signed_out') return <Navigate to={`/sign-in?next=${next}`} replace />;
  return <>{children}</>;
}

/**
 * Where a person without a usable membership goes: signed out → sign-in (with a safe way back), several memberships
 * and none chosen → choose, none active (only pending) → the account page to accept one. Null when all is well.
 */
export function useMembershipRedirect(): ReactNode | null {
  const { status, me, membership } = useSession();
  const next = useNextParam();
  if (status === 'checking') return <Checking />;
  if (status === 'unreachable') return <Unreachable />;
  if (status === 'signed_out' || !me) return <Navigate to={`/sign-in?next=${next}`} replace />;
  if (!membership) return <Navigate to={me.memberships.length > 1 ? `/choose?next=${next}` : '/account'} replace />;
  return null;
}

/**
 * A page for some roles only (a typed address to another role's page is refused here; the API refuses it too).
 * Keyed by the membership: choosing another membership REMOUNTS the page, so nothing read for the previous one stays.
 */
export function RequireMembership({ roles, children }: { roles: readonly Role[]; children: ReactNode }) {
  const { membership, role } = useSession();
  const redirect = useMembershipRedirect();
  if (redirect) return <>{redirect}</>;
  if (!role || !roles.includes(role)) {
    return (
      <section aria-labelledby="not-your-page">
        <h1 id="not-your-page">{TEXT.guard.notYourPage}</h1>
        <p>{TEXT.guard.notYourPageBody}</p>
        {role ? <p><Link to={homeFor(role)}>{TEXT.guard.goHome}</Link></p> : null}
      </section>
    );
  }
  return <Fragment key={membership?.id}>{children}</Fragment>;
}
