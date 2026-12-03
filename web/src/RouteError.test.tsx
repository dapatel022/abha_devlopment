/** Web review round 1 — Y-12 / SEC-5 / UX-14: our own error page, never React Router's default or a stack trace. */
import { render, screen } from '@testing-library/react';
import { createMemoryRouter } from 'react-router';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { AppRouter, routes } from './App';
import { ROOT_OPTIONS } from './rootOptions';
import { DOCTOR_M, me, storeSession } from './test/people';
import { fakeServer, json } from './test/server';

vi.mock('./areas/patient/PatientArea', () => ({
  default: function Broken(): never { throw new Error('boom: secret-detail at Broken (PatientArea.tsx:1:1)'); },
}));
vi.mock('./areas/clinic/ClinicArea', () => ({
  default: function Broken(): never { throw new Error('boom: clinic-detail'); },
}));

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

function open(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  return render(<AppRouter router={router} />, { onCaughtError: ROOT_OPTIONS.onCaughtError, onRecoverableError: ROOT_OPTIONS.onRecoverableError });
}

describe('a render crash', () => {
  test('a_render_crash_shows_plain_words_without_stack_or_console', async () => {
    const spy = vi.spyOn(console, 'error');
    open('/o');
    expect(await screen.findByRole('heading', { name: 'Something went wrong' })).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/Unexpected Application Error|secret-detail|boom|PatientArea\.tsx/);
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Go back' })).toBeInTheDocument();
    // kills: React Router's boundary (or React's root default) writing the error to the console.
    expect(spy).not.toHaveBeenCalled();
  });

  test('a_dashboard_page_crash_keeps_the_shell', async () => {
    const spy = vi.spyOn(console, 'error');
    storeSession({ membershipId: DOCTOR_M.id });
    fakeServer({ 'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])) });
    open('/orders');
    expect(await screen.findByRole('heading', { name: 'Something went wrong' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('clinic-detail');
    expect(spy).not.toHaveBeenCalled();
  });

  test('every_route_has_our_error_element', () => {
    const walk = (list: typeof routes): number => list.reduce((n, r) => {
      // kills: a route without errorElement (React Router's default page with the stack trace).
      expect(r.errorElement, `route ${r.path ?? '(layout)'}`).toBeTruthy();
      return n + 1 + (r.children ? walk(r.children) : 0);
    }, 0);
    expect(walk(routes)).toBeGreaterThan(10);
  });
});
