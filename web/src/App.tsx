import { Suspense, lazy } from 'react';
import { RouterProvider, createBrowserRouter } from 'react-router';
import { TEXT } from './text/en';

// Each area is its own chunk; the patient pages (/o) must stay small for phones (scripts/check-bundle.mjs).
const PatientArea = lazy(() => import('./areas/patient/PatientArea'));

function SignInPlaceholder() {
  return <main id="main"><h1>{TEXT.signIn.title}</h1></main>;
}

function makeRouter() {
  return createBrowserRouter([
    { path: '/o/*', element: <Suspense fallback={null}><PatientArea /></Suspense> },
    { path: '*', element: <SignInPlaceholder /> },
  ]);
}

export function App() {
  return <RouterProvider router={makeRouter()} />;
}
