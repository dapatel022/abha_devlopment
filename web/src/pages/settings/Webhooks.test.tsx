import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { LADMIN_M, me, storeSession } from '../../test/people';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const DELIVERIES = 'GET /api/v1/members/me/webhook-deliveries';
const SECRET = 'whsec_SecretShownOnce_ZZZ_value';

function delivery(i: number, status: Schemas['DeliveryStatus'],
  over: Partial<Schemas['DeliveryOut']> = {}): Schemas['DeliveryOut'] {
  return { id: `dddddddd-0000-4000-8000-${String(i).padStart(12, '0')}`, event_id: `eeeeeeee-0000-4000-8000-${String(i).padStart(12, '0')}`,
    event_type: 'order.status_changed', order_id: 'ffffffff-0000-4000-8000-000000000001', seq: i, status, attempts: 3,
    last_status_code: status === 'FAILED' ? 500 : 200, last_error: status === 'FAILED' ? 'HTTP_5XX' : null,
    created_at: '2026-12-03T08:35:00Z', last_attempt_at: '2026-12-03T08:40:00Z', delivered_at: null,
    replay_count: 0, ...over };
}

function setup(extra: Record<string, () => Response | Promise<Response>> = {}) {
  storeSession({ membershipId: LADMIN_M.id });
  return fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([LADMIN_M])),
    // A slice of the profile: the webhooks page reads only these two fields.
    'GET /api/v1/members/me': () => json(200, { webhook_url: 'https://lis.example/hooks',
      pending_webhook_url: null } satisfies Partial<Schemas['MemberProfileOut']>),
    [DELIVERIES]: () => json(200, { items: [delivery(1, 'FAILED'), delivery(2, 'DELIVERED')] } satisfies Schemas['DeliveryPage']),
    ...extra,
  });
}

describe('webhooks', () => {
  test('webhook_secret_shown_once_and_rotating_warns_no_overlap', async () => {
    const user = userEvent.setup();
    const server = setup({ 'POST /api/v1/members/me/webhook-secret': () => json(201, { secret: SECRET,
      created_at: '2026-12-03T08:35:00Z', scheme: 'hmac-sha256', signature_header: 'X-Network-Signature' } satisfies Schemas['SecretOut']) });
    renderAt('/settings/webhooks');
    await user.click(await screen.findByRole('button', { name: 'Create or rotate the signing secret' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/old secret stops signing at once/)).toBeInTheDocument();
    expect(within(dialog).getByText(/retried, so nothing is lost, but they arrive late/)).toBeInTheDocument();
    expect(server.called('POST /api/v1/members/me/webhook-secret')).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Make a new secret' }));
    expect(await screen.findByText(SECRET)).toBeInTheDocument();
    expect(screen.getByText('X-Network-Signature')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'I have stored it' }));
    expect(document.body.textContent).not.toContain(SECRET);
  });

  test('deliveries_list_with_status_filter', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt('/settings/webhooks');
    expect(await screen.findByText('HTTP_5XX')).toBeInTheDocument();
    expect(screen.getAllByText('Failed').length).toBeGreaterThan(0);
    await user.selectOptions(screen.getByLabelText('Show deliveries'), 'FAILED');
    await waitFor(() => expect(server.calls.some((c) => c.url === '/api/v1/members/me/webhook-deliveries?status=FAILED&limit=50'))
      .toBe(true));
  });

  test('replay_failed_and_replay_one', async () => {
    const user = userEvent.setup();
    const one = `POST /api/v1/members/me/webhook-deliveries/${delivery(1, 'FAILED').id}/replay`;
    const server = setup({
      'POST /api/v1/members/me/webhook-deliveries/replay-failed': () => json(200,
        { replayed: 2 } satisfies Schemas['ReplayedOut']),
      [one]: () => json(200, delivery(1, 'PENDING', { replay_count: 1 })),
    });
    renderAt('/settings/webhooks');
    await user.click(await screen.findByRole('button', { name: 'Send every failed delivery again' }));
    expect(await screen.findByText('2 deliveries queued again.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Send delivery 1 again' }));
    await waitFor(() => expect(server.called(one)).toHaveLength(1));
    expect(screen.queryByRole('button', { name: 'Send delivery 2 again' })).toBeNull();   // delivered: no replay
  });

  test('replay_limit_reached_message', async () => {
    const user = userEvent.setup();
    setup({ [`POST /api/v1/members/me/webhook-deliveries/${delivery(1, 'FAILED').id}/replay`]:
      () => refusal(409, 'REPLAY_LIMIT', 'Replayed too often') });
    renderAt('/settings/webhooks');
    await user.click(await screen.findByRole('button', { name: 'Send delivery 1 again' }));
    expect(await screen.findByText(/already been sent again 3 times/)).toBeInTheDocument();
  });

  test('webhooks_page_is_axe_clean', async () => {
    setup();
    const { container } = renderAt('/settings/webhooks');
    await screen.findByText('HTTP_5XX');
    await expectNoAxeViolations(container);
  });
});
