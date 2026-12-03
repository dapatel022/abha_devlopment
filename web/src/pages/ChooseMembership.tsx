import { Link, useNavigate, useSearchParams } from 'react-router';
import { safeNext } from '../auth/next';
import { asRole, homeFor } from '../auth/roles';
import { useSession } from '../auth/SessionProvider';
import { ROLE_TEXT } from '../text/roles';
import { TEXT } from '../text/en';
import { usePageTitle } from '../ui/usePageTitle';

/** Several memberships: choose once per tab which one this tab acts for (sent as X-Membership-Id). */
export default function ChooseMembership() {
  const { me, choose } = useSession();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const next = safeNext(params.get('next'));
  usePageTitle(TEXT.choose.title);
  if (!me) return null;
  return (
    <>
      <h1>{TEXT.choose.title}</h1>
      <ul className="plain-list">
        {me.memberships.map((m) => {
          const role = asRole(m.role);
          return (
            <li key={m.id}>
              <button type="button" className="choice" disabled={!role} onClick={() => {
                if (!role) return;
                choose(m.id);
                navigate(next !== '/' ? next : homeFor(role), { replace: true });
              }}>
                <span dir="auto">{m.legal_name ?? TEXT.shell.networkOperator}</span>
                <span className="muted"> — {role ? ROLE_TEXT[role] : m.role}</span>
              </button>
            </li>
          );
        })}
      </ul>
      {me.pending_memberships.length > 0 ? <p><Link to="/account">{TEXT.choose.pending}</Link></p> : null}
    </>
  );
}
