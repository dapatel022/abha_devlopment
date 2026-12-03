/** Web review round 1 — UX-15: focus moves to the page heading on navigation; each page has its own title. */
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../api/types';
import { DOCTOR_M, me, storeSession } from '../test/people';
import { renderAt } from '../test/render';
import { fakeServer, json } from '../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

describe('page change', () => {
  test('route_change_focuses_h1_and_sets_title', async () => {
    storeSession({ membershipId: DOCTOR_M.id });
    fakeServer({
      'GET /api/v1/auth/me': () => json(200, me([DOCTOR_M])),
      'GET /api/v1/orders': () => json(200, { items: [], total: 0, limit: 50, offset: 0 } satisfies Schemas['OrderPage']),
      'GET /api/v1/catalogue/tests': () => json(200, { items: [], total: 0 } satisfies Schemas['CataloguePage']),
    });
    const { router } = renderAt('/orders');
    expect(await screen.findByRole('heading', { level: 1, name: 'Orders' })).toBeInTheDocument();
    await waitFor(() => expect(document.title).toBe('Orders — Health Order Network'));
    await act(async () => { await router.navigate('/orders/new'); });
    const h1 = await screen.findByRole('heading', { level: 1, name: 'New order' });
    await waitFor(() => expect(h1).toHaveFocus());
    expect(document.title).toBe('New order — Health Order Network');
  });

  test('sign_in_sets_its_title_and_the_code_field_gets_focus_after_send', async () => {
    const user = userEvent.setup();
    fakeServer({ 'POST /api/v1/auth/otp/request': () => json(202, { challenge_id: 'c1',
      expires_in_seconds: 300 } satisfies Schemas['OtpRequested']) });
    renderAt('/sign-in');
    await screen.findByRole('heading', { name: 'Sign in' });
    expect(document.title).toBe('Sign in — Health Order Network');
    await user.type(screen.getByLabelText(/Mobile number/), '9812340401');
    await user.click(screen.getByRole('button', { name: 'Send code' }));
    await waitFor(() => expect(screen.getByLabelText(/6-digit code/)).toHaveFocus());
  });
});
