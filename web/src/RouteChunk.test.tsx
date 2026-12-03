/** Web review round 1 — Y-12 / UX-14 / SEC-5: a lazy chunk that fails to load, and the patient token scrub. */
import { render, screen } from '@testing-library/react';
import { createMemoryRouter } from 'react-router';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { AppRouter, routes } from './App';
import { ROOT_OPTIONS } from './rootOptions';

vi.mock('./areas/public/PublicArea', () => { throw new Error('Failed to fetch dynamically imported module'); });
vi.mock('./areas/patient/PatientArea', () => { throw new Error('Failed to fetch dynamically imported module'); });

afterEach(() => { vi.restoreAllMocks(); document.body.innerHTML = ''; });

describe('a chunk that cannot load', () => {
  test('chunk_load_failure_shows_try_again', async () => {
    const router = createMemoryRouter(routes, { initialEntries: ['/join'] });
    render(<AppRouter router={router} />, { onCaughtError: ROOT_OPTIONS.onCaughtError, onRecoverableError: ROOT_OPTIONS.onRecoverableError });
    expect(await screen.findByRole('button', { name: 'Try again' })).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('dynamically imported');
  });

  test('fragment_is_scrubbed_even_if_the_patient_chunk_fails', async () => {
    const token = `onp_${'Z'.repeat(43)}`;
    window.history.replaceState(null, '', `/o#${token}`);
    const root = document.createElement('div');
    root.id = 'root';
    document.body.appendChild(root);
    await import('./main');
    // kills: the scrub living only inside the lazy patient chunk (the token stays in the address bar).
    expect(window.location.hash).toBe('');
    expect(JSON.parse(sessionStorage.getItem('onp.link') ?? '{}').token).toBe(token);
    expect(await screen.findByRole('button', { name: 'Try again' })).toBeInTheDocument();
  });
});
