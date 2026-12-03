/** Web review round 1 — UX-14: words while the patient's chunk loads on a slow phone (never a blank page). */
import { render, screen } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { createMemoryRouter } from 'react-router';
import { describe, expect, test, vi } from 'vitest';
import { AppRouter, routes } from './App';

vi.mock('./areas/patient/PatientArea', () => new Promise(() => undefined));
vi.mock('./areas/public/PublicArea', () => new Promise(() => undefined));

describe('loading words', () => {
  test('patient_route_shows_words_while_loading', async () => {
    render(<AppRouter router={createMemoryRouter(routes, { initialEntries: ['/o'] })} />);
    expect(await screen.findByRole('status')).toHaveTextContent('Opening your page…');
  });

  test('public_route_shows_words_while_loading', async () => {
    render(<AppRouter router={createMemoryRouter(routes, { initialEntries: ['/join'] })} />);
    expect(await screen.findByRole('status')).toHaveTextContent(/Loading…|Opening your page…/);
  });

  test('index_html_has_words_before_any_script_runs', () => {
    const html = readFileSync(join(process.cwd(), 'index.html'), 'utf8');
    expect(html).toMatch(/<div id="root"><p[^>]*>Opening your page…<\/p><\/div>/);
  });
});
