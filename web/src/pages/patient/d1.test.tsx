/**
 * Plan WEB D1 (found by writing the ABDM journey, e2e/abdm.spec.ts): after the patient says "yes" on an order that
 * CARRIES an ABHA, the API answers WAITING_FOR_ABHA_CHECK — "please confirm your ABHA: ABDM will send a code to the
 * mobile number registered with your ABHA" — but the page offered that step only on an order sent WITHOUT an ABHA. The
 * patient was told to do something the page did not let them do (DONT-DO #130). The order's own ABHA is checked with
 * `POST /patient/order/abha/verify/start {method}` — no ABHA typed (backend/app/abdm/router_verify.py, abdm-check.sh
 * step 7) — then the code.
 */
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { PATIENT_HEADER, PATIENT_TEST_NAMES, patientOrder, patientValue, storePatientSession, apiShaped } from '../../test/patient';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const ORDER = patientOrder({ status: 'COMPLETED', results_available: true, can_choose_lab: false,
  can_decide_later: false, can_cancel: false, lab: { id: 'l1', name: 'City Lab', opening_hours: [],
    address: { line1: '5 Road', line2: null, city: 'Bengaluru', pincode: '560034' } } });

const RESULTS: Schemas['PatientResultsOut'] = apiShaped({ order_id: ORDER.id, status: 'COMPLETED', tests_reported: ['CBC'],
  tests_pending: [], tests_not_performed: [], complete: true, critical_notice: null, patient: PATIENT_HEADER,
  test_names: PATIENT_TEST_NAMES, reports: [{ id: 'aaaaaaaa-0000-4000-8000-000000000001', version: 1, tests: ['CBC'],
    critical: false, created_at: '2026-12-03T08:35:00Z', correction: null, corrected_later: [],
    values: [patientValue({ test_code: 'CBC', value_quantity: '13.1', unit: 'g/dL', flag: 'NORMAL' })] }] });

const CHECK = 'Thank you. Before the results of this order are added, please confirm your ABHA: ABDM will send a code to '
  + 'the mobile number registered with your ABHA.';
function abha(over: Partial<Schemas['AbhaOut']> = {}): Schemas['AbhaOut'] {
  return { can_add: true, reason: null, question: 'Add the results of this order to your ABHA record?',
    decision: 'AGREED', recorded_at: '2026-12-03T08:40:00Z', publish_status: 'WAITING_FOR_ABHA_CHECK', message: CHECK,
    abha_mask: 'XXXX-XXXX-XX-1234', abha_address_mask: null, abha_verified: false, ...over };
}
const START: Schemas['VerifyStartOut'] = { attempt_id: 'a77e0000-0000-4000-8000-000000000001', expires_in_seconds: 600,
  sent_to: '******9012' };
const ADDING = 'The results of this order are being added to your ABHA record.';
const VERIFIED: Schemas['VerifyOut'] = { verified: true, kyc_verified: true, abha_mask: 'XXXX-XXXX-XX-1234',
  abha_address_mask: 'me***@sbx', abha: abha({ abha_verified: true, publish_status: 'ADDING', message: ADDING }) };

function open(a: Schemas['AbhaOut'], extra: Record<string, Handler> = {}) {
  storePatientSession();
  const server = fakeServer({
    'GET /api/v1/patient/order': () => json(200, ORDER),
    'GET /api/v1/patient/order/results': () => json(200, RESULTS),
    'GET /api/v1/patient/order/abha': () => json(200, a),
    ...extra,
  });
  return { server, ...renderAt('/o') };
}

const TITLE = 'Confirm the ABHA on this order';

describe('the check of the ABHA the order carries (D1)', () => {
  test('waiting_for_abha_check_offers_the_check_of_the_orders_own_abha', async () => {
    const user = userEvent.setup();
    const { server } = open(abha(), {
      'POST /api/v1/patient/order/abha/verify/start': () => json(200, START),
      'POST /api/v1/patient/order/abha/verify/confirm': () => json(200, VERIFIED),
    });
    expect(await screen.findByTestId('abha-message')).toHaveTextContent(CHECK);
    expect(screen.getByRole('heading', { name: TITLE })).toBeInTheDocument();
    // Nothing is typed: the ABHA is the order's (kills: asking the patient to type the order's own ABHA again).
    expect(screen.queryByRole('textbox', { name: /^ABHA number/ })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Ask ABDM for the code' }));
    expect(server.called('POST /api/v1/patient/order/abha/verify/start')[0]?.body).toEqual({ method: 'ABHA_NUMBER' });
    expect(await screen.findByText('ABDM sent a code to ******9012.')).toBeInTheDocument();
    await user.type(screen.getByLabelText(/Code from ABDM/), '123456');
    await user.click(screen.getByRole('button', { name: 'Confirm my ABHA' }));
    expect(await screen.findByText('Your ABHA is confirmed for this order.')).toBeInTheDocument();
    // The answer was given above: the check never sends one (kills: an `agree` added by the check).
    expect(server.called('POST /api/v1/patient/order/abha/verify/confirm')[0]?.body)
      .toEqual({ attempt_id: START.attempt_id, otp: '123456' });
    // The API's next status and message replace the old ones; the check is gone.
    expect(screen.getByTestId('abha-message')).toHaveTextContent(ADDING);
    expect(screen.queryByRole('heading', { name: TITLE })).toBeNull();
  });

  test('an_order_with_only_an_abha_address_is_checked_by_its_address', async () => {
    const user = userEvent.setup();
    const { server } = open(abha({ abha_mask: null, abha_address_mask: 'me***@sbx' }), {
      'POST /api/v1/patient/order/abha/verify/start': () => json(200, START),
    });
    await user.click(await screen.findByRole('button', { name: 'Ask ABDM for the code' }));
    expect(server.called('POST /api/v1/patient/order/abha/verify/start')[0]?.body).toEqual({ method: 'ABHA_ADDRESS' });
  });

  test('the_check_is_offered_only_while_the_api_waits_for_it', async () => {
    for (const a of [abha({ publish_status: 'ADDED', message: 'added' }), abha({ abha_verified: true }),
      abha({ publish_status: null, decision: null, recorded_at: null, message: 'You decide.' })]) {
      const { unmount } = open(a);
      await screen.findByTestId('abha-message');
      expect(screen.queryByRole('heading', { name: TITLE })).toBeNull();
      expect(screen.queryByRole('heading', { name: 'Confirm your own ABHA' })).toBeNull();
      unmount();
      vi.unstubAllGlobals();
    }
  });

  test('a_person_mismatch_is_said_as_the_api_says_it', async () => {
    const user = userEvent.setup();
    const said = 'ABDM\'s details for this ABHA (name, gender or year of birth) are not those of the person this order '
      + 'is for; nothing was bound.';
    open(abha(), {
      'POST /api/v1/patient/order/abha/verify/start': () => json(200, START),
      'POST /api/v1/patient/order/abha/verify/confirm': () => refusal(409, 'ABHA_PERSON_MISMATCH', said),
    });
    await user.click(await screen.findByRole('button', { name: 'Ask ABDM for the code' }));
    await user.type(await screen.findByLabelText(/Code from ABDM/), '123456');
    await user.click(screen.getByRole('button', { name: 'Confirm my ABHA' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(said);
  });

  test('abdm_off_hides_the_check', async () => {
    const user = userEvent.setup();
    open(abha(), { 'POST /api/v1/patient/order/abha/verify/start': () => refusal(409, 'ABDM_OFF', 'off') });
    await user.click(await screen.findByRole('button', { name: 'Ask ABDM for the code' }));
    expect(await screen.findByText('Confirming an ABHA is not available right now.')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('heading', { name: TITLE })).toBeNull());
  });

  test('the_check_is_axe_clean', async () => {
    const user = userEvent.setup();
    const { container } = open(abha(), { 'POST /api/v1/patient/order/abha/verify/start': () => json(200, START) });
    await user.click(await screen.findByRole('button', { name: 'Ask ABDM for the code' }));
    await screen.findByLabelText(/Code from ABDM/);
    await expectNoAxeViolations(container);
  });
});
