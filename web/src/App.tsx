import { Suspense, lazy, useState, type ComponentType, type LazyExoticComponent } from 'react';
import { Navigate, Outlet, RouterProvider, createBrowserRouter, type RouteObject } from 'react-router';
import { Checking, RequireMembership, RequireSession, Unreachable } from './auth/RequireMembership';
import { PAGES, homeFor, type Area } from './auth/roles';
import { SessionProvider, useSession } from './auth/SessionProvider';
import Account from './pages/Account';
import ChooseMembership from './pages/ChooseMembership';
import SignIn from './pages/SignIn';
import { AppShell } from './shell/AppShell';
import { PlainShell } from './shell/PlainShell';
import { TEXT } from './text/en';
import { RouteError, RouteErrorBody } from './ui/RouteError';

// Each area is its own chunk (plan A5); the patient pages (/o) must stay small for phones (scripts/check-bundle.mjs).
const PatientArea = lazy(() => import('./areas/patient/PatientArea'));
const PublicArea = lazy(() => import('./areas/public/PublicArea'));
const AREAS: Record<Area, LazyExoticComponent<ComponentType<{ title: string; path: string }>>> = {
  clinic: lazy(() => import('./areas/clinic/ClinicArea')),
  lab: lazy(() => import('./areas/lab/LabArea')),
  operator: lazy(() => import('./areas/operator/OperatorArea')),
  settings: lazy(() => import('./areas/settings/SettingsArea')),
};

const loading = <p role="status" className="muted">{TEXT.state.loading}</p>;
/** Words while a lazy chunk downloads on a slow phone — never a blank page (UX-14). */
const opening = <main id="main" tabIndex={-1}><p role="status" className="muted">{TEXT.opening}</p></main>;
/** Our own error page on EVERY route (web review r1, Y-12 / SEC-5): never React Router's default page with a stack. */
const crashed = <RouteError />;
const crashedInShell = <RouteErrorBody />;

/** `/`: the person's own start page, or sign-in. */
function Home() {
  const { status, me, membership, role, endedBy } = useSession();
  if (status === 'checking') return <Checking />;
  if (status === 'unreachable') return <Unreachable />;
  if (status === 'signed_out' || !me) return <Navigate to={endedBy === 'idle' ? '/sign-in?why=idle' : '/sign-in'} replace />;
  if (membership && role) return <Navigate to={homeFor(role)} replace />;
  return <Navigate to={me.memberships.length > 1 ? '/choose' : '/account'} replace />;
}

function NotFound() {
  return (
    <main id="main" tabIndex={-1}>
      <h1>{TEXT.notFound.title}</h1>
      <p><a href="/">{TEXT.notFound.home}</a></p>
    </main>
  );
}

export const routes: RouteObject[] = [
  // The patient's pages never touch the dashboard session (their own link → code door, A20).
  { path: '/o', element: <Suspense fallback={opening}><PatientArea /></Suspense>, errorElement: crashed },
  { path: '/o/new', element: <Suspense fallback={opening}><PatientArea /></Suspense>, errorElement: crashed },
  // Invite and key-claim links need no session: outside SessionProvider, so a stale dashboard session's 401 can never
  // redirect with the link's token in `next` (web review r1, SEC-10). One route each (optional token): moving the
  // token out of the address re-renders, never remounts, the page.
  { path: '/join/:token?', element: <Suspense fallback={opening}><PublicArea kind="join" /></Suspense>, errorElement: crashed },
  { path: '/claim-key/:token?', element: <Suspense fallback={opening}><PublicArea kind="claim-key" /></Suspense>,
    errorElement: crashed },
  {
    element: <SessionProvider><Outlet /></SessionProvider>,
    errorElement: crashed,
    children: [
      { path: '/', element: <Home />, errorElement: crashed },
      { path: '/sign-in', element: <SignIn />, errorElement: crashed },
      { path: '/choose', element: <RequireSession><PlainShell><ChooseMembership /></PlainShell></RequireSession>,
        errorElement: crashed },
      { path: '/account', element: <RequireSession><PlainShell><Account /></PlainShell></RequireSession>,
        errorElement: crashed },
      {
        element: <AppShell />,
        errorElement: crashed,
        children: PAGES.map((page) => {
          const Page = AREAS[page.area];
          return {
            path: page.path,
            // Inside the shell: the header and menu stay, only the page area shows the error.
            errorElement: crashedInShell,
            element: (
              <RequireMembership roles={page.roles}>
                <Suspense fallback={loading}><Page title={page.title} path={page.path} /></Suspense>
              </RequireMembership>
            ),
          };
        }),
      },
      { path: '*', element: <NotFound />, errorElement: crashed },
    ],
  },
];

/** React Router's own boundary logs a caught error to the console unless told otherwise: we log nothing. */
const quiet = (): void => undefined;

export function AppRouter({ router }: { router: ReturnType<typeof createBrowserRouter> }) {
  return <RouterProvider router={router} onError={quiet} />;
}

export function App() {
  const [router] = useState(() => createBrowserRouter(routes));
  return <AppRouter router={router} />;
}
