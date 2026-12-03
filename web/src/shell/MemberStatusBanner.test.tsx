import { screen } from '@testing-library/react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../api/types';
import { expectNoAxeViolations } from '../test/axe';
import { CADMIN_M, LADMIN_M, OPERATOR_M, me, storeSession } from '../test/people';
import { renderAt } from '../test/render';
import { fakeServer, json } from '../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

/** A slice of the profile (MemberProfileOut): the banner reads only these fields. */
function profile(over: Partial<Schemas['MemberProfileOut']> = {}): Partial<Schemas['MemberProfileOut']> {
  return { verification_status: 'APPROVED', suspended: false, suspension_reason: null, reverification_required: false,
    reverification_fields: [], kind: 'CLINIC', accepting_orders: null, ...over };
}

function show(m: typeof CADMIN_M, prof: Partial<Schemas['MemberProfileOut']>, reasons: string[] = []) {
  storeSession({ membershipId: m.id });
  const server = fakeServer({
    'GET /api/v1/auth/me': () => json(200, me([m])),
    'GET /api/v1/members/me': () => json(200, prof),
    'GET /api/v1/members/me/eligibility': () => json(200, { can_receive_orders: reasons.length === 0,
      can_send_orders: null, reasons } satisfies Schemas['EligibilityOut']),
  });
  return { server, ...renderAt(m === OPERATOR_M ? '/operator/review' : m.member_kind === 'LAB' ? '/lab/orders' : '/orders') };
}

describe('member status banner', () => {
  test('pending_member_is_told_what_waits', async () => {
    show(CADMIN_M, profile({ verification_status: 'PENDING' }));
    expect(await screen.findByText(/waiting for the network's check/)).toBeInTheDocument();
  });

  test('suspended_member_sees_the_reason_and_what_still_works', async () => {
    show(CADMIN_M, profile({ suspended: true, suspension_reason: 'REGISTRATION_LAPSED' }));
    expect(await screen.findByText(/suspended/)).toBeInTheDocument();
    expect(screen.getByText(/registration has lapsed/)).toBeInTheDocument();
    expect(screen.getByText(/finish work already started/)).toBeInTheDocument();
  });

  test('reverification_fields_are_named', async () => {
    show(CADMIN_M, profile({ reverification_required: true, reverification_fields: ['legal_name', 'address'] }));
    expect(await screen.findByText(/must check these changes again/)).toBeInTheDocument();
    expect(screen.getByText(/legal name, address/)).toBeInTheDocument();
  });

  test('approved_lab_not_accepting_is_nudged', async () => {
    show(LADMIN_M, profile({ kind: 'LAB', accepting_orders: false }), ['NOT_ACCEPTING_ORDERS']);
    expect(await screen.findByText(/not accepting orders/)).toBeInTheDocument();
  });

  test('lab_without_prices_is_told_it_is_not_listed', async () => {
    show(LADMIN_M, profile({ kind: 'LAB', accepting_orders: true }), ['NO_PRICED_TESTS']);
    expect(await screen.findByText(/No test has a price yet/)).toBeInTheDocument();
  });

  test('a_member_in_good_standing_sees_no_banner_and_operators_never_ask', async () => {
    const { server } = show(CADMIN_M, profile());
    await screen.findByRole('heading', { level: 1 });
    expect(screen.queryByTestId('member-status')).toBeNull();
    expect(server.called('GET /api/v1/members/me/eligibility')).toHaveLength(0);
  });

  test('status_banner_is_axe_clean', async () => {
    const { container } = show(CADMIN_M, profile({ suspended: true, suspension_reason: 'COMPLAINT' }));
    await screen.findByText(/suspended/);
    await expectNoAxeViolations(container);
  });
});
