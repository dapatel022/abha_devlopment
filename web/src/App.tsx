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

/** `/`: the person's own start page, or sign-in. */
function Home() {
  const { status, me, membership, role } = useSession();
  if (status === 'checking') return <Checking />;
  if (status === 'unreachable') return <Unreachable />;
  if (status === 'signed_out' || !me) return <Navigate to="/sign-in" replace />;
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
  { path: '/o', element: <Suspense fallback={null}><PatientArea /></Suspense> },
  { path: '/o/new', element: <Suspense fallback={null}><PatientArea /></Suspense> },
  {
    element: <SessionProvider><Outlet /></SessionProvider>,
    children: [
      { path: '/', element: <Home /> },
      { path: '/sign-in', element: <SignIn /> },
      { path: '/choose', element: <RequireSession><PlainShell><ChooseMembership /></PlainShell></RequireSession> },
      { path: '/account', element: <RequireSession><PlainShell><Account /></PlainShell></RequireSession> },
      // One route each (optional token): moving the token out of the address re-renders, never remounts, the page.
      { path: '/join/:token?', element: <Suspense fallback={null}><PublicArea kind="join" /></Suspense> },
      { path: '/claim-key/:token?', element: <Suspense fallback={null}><PublicArea kind="claim-key" /></Suspense> },
      {
        element: <AppShell />,
        children: PAGES.map((page) => {
          const Page = AREAS[page.area];
          return {
            path: page.path,
            element: (
              <RequireMembership roles={page.roles}>
                <Suspense fallback={loading}><Page title={page.title} path={page.path} /></Suspense>
              </RequireMembership>
            ),
          };
        }),
      },
      { path: '*', element: <NotFound /> },
    ],
  },
];

export function App() {
  const [router] = useState(() => createBrowserRouter(routes));
  return <RouterProvider router={router} />;
}
