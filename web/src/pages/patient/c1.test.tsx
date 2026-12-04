/** Plan WEB C1: "Text me a new link" (B1b renew, B1c find), `/o/new`, and the orderer wording (B2). The coordinator's
 *  ruling on B1c ("find can revoke a live link"): a revoked or replaced link's page — and a visit ended by it — tells
 *  the person a newer link may have been sent and to use the latest text. */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { LINK, PATIENT_HEADER, PATIENT_TEST_NAMES, apiShaped, arriveWithLink, patientOrder, patientValue,
  storePatientSession } from '../../test/patient';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/'); });

const RENEW = 'POST /api/v1/patient-links/renew';
const FIND = 'POST /api/v1/patient-links/find';
const ACCEPTED = () => json(202, { status: 'ACCEPTED' } satisfies Schemas['Accepted']);
const NEWER = 'A newer link may have been sent to your phone — use the latest text.';
const SENT = /If we can send a new link for this order, it is on its way/;

function deadLinkServer(extra: Record<string, Handler> = {}) {
  return fakeServer({
    'POST /api/v1/patient-links/peek': () => refusal(404, 'LINK_NOT_FOUND', 'This link is not valid.'),
    [RENEW]: ACCEPTED, [FIND]: ACCEPTED, ...extra,
  });
}

describe('a link that no longer opens (B1b renew)', () => {
  test('not_found_page_offers_text_me_a_new_link', async () => {
    const user = userEvent.setup();
    const s = deadLinkServer();
    arriveWithLink();
    renderAt('/o');
    expect(await screen.findByRole('heading', { name: 'This link cannot be opened' })).toBeInTheDocument();
    expect(screen.getByText(NEWER)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Text me a new link' }));
    expect(await screen.findByText(SENT)).toBeInTheDocument();
    // The old token goes in the BODY only, once; the page says the same whatever the server did.
    expect(s.called(RENEW).map((c) => c.body)).toEqual([{ token: LINK }]);
    expect(s.called(RENEW)[0]!.url).toBe('/api/v1/patient-links/renew');
    // Nothing of the dead link is kept in the tab.
    expect(sessionStorage.getItem('onp.link')).toBeNull();
    // One press per visit of the page: the button gives way to the confirmation.
    expect(screen.queryByRole('button', { name: 'Text me a new link' })).toBeNull();
  });

  test('a_visit_ended_by_a_replaced_link_says_use_the_latest_text_and_offers_renew', async () => {
    // Someone used "find" (or the clinic resent): the old link is revoked and its session ends (401) — the page looks
    // at the link again (404) and lands on the same page.
    const user = userEvent.setup();
    const s = deadLinkServer({
      'GET /api/v1/patient/order': () => refusal(401, 'PATIENT_SESSION_INVALID', 'Open your link again'),
    });
    storePatientSession();
    renderAt('/o');
    expect(await screen.findByText(NEWER)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Text me a new link' }));
    expect(await screen.findByText(SENT)).toBeInTheDocument();
    expect(s.called(RENEW)[0]!.body).toEqual({ token: LINK });
  });

  test('a_failed_renew_says_so_and_can_be_tried_again', async () => {
    const user = userEvent.setup();
    let calls = 0;
    deadLinkServer({ [RENEW]: () => { calls += 1; return calls === 1 ? refusal(503, 'UNAVAILABLE', 'x') : ACCEPTED(); } });
    arriveWithLink();
    renderAt('/o');
    await user.click(await screen.findByRole('button', { name: 'Text me a new link' }));
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Text me a new link' }));
    expect(await screen.findByText(SENT)).toBeInTheDocument();
  });

  test('the_not_found_and_no_link_pages_point_to_the_find_page', async () => {
    deadLinkServer();
    arriveWithLink();
    renderAt('/o');
    expect(await screen.findByRole('link', { name: /Find your order with your phone number/ })).toHaveAttribute('href', '/o/new');
  });

  test('not_found_page_is_axe_clean', async () => {
    deadLinkServer();
    arriveWithLink();
    const { container } = renderAt('/o');
    await screen.findByText(NEWER);
    await expectNoAxeViolations(container);
  });
});

describe('/o/new — find by phone and order reference (B1c)', () => {
  test('new_link_page_needs_phone_and_reference_labelled_order_reference', async () => {
    const user = userEvent.setup();
    const s = deadLinkServer();
    renderAt('/o/new');
    const phone = await screen.findByLabelText(/Mobile number the order was made for/);
    const ref = screen.getByLabelText(/^Order reference/);
    await user.click(screen.getByRole('button', { name: 'Text me a new link' }));
    expect(await screen.findByText(/Type the 10-digit mobile number/)).toBeInTheDocument();
    expect(screen.getByText(/The order reference has 8 letters and digits/)).toBeInTheDocument();
    expect(s.called(FIND)).toHaveLength(0);
    await user.type(phone, '98123 40401');
    await user.type(ref, 'abcd-0123');
    await user.click(screen.getByRole('button', { name: 'Text me a new link' }));
    expect(await screen.findByText(SENT)).toBeInTheDocument();
    // The reference as typed (the server normalises it); the phone as +91 and 10 digits.
    expect(s.called(FIND)[0]!.body).toEqual({ phone: '+919812340401', short_ref: 'abcd-0123' });
    expect(s.called(FIND)[0]!.url).toBe('/api/v1/patient-links/find');
  });

  test('a_reference_that_is_not_8_hex_digits_is_refused_before_sending', async () => {
    const user = userEvent.setup();
    const s = deadLinkServer();
    renderAt('/o/new');
    await user.type(await screen.findByLabelText(/Mobile number the order was made for/), '9812340401');
    await user.type(screen.getByLabelText(/^Order reference/), 'WXYZ-1234');
    await user.click(screen.getByRole('button', { name: 'Text me a new link' }));
    expect(await screen.findByText(/The order reference has 8 letters and digits/)).toBeInTheDocument();
    expect(s.called(FIND)).toHaveLength(0);
  });

  test('both_show_the_same_neutral_confirmation', async () => {
    const user = userEvent.setup();
    deadLinkServer();
    arriveWithLink();
    const first = renderAt('/o');
    await user.click(await screen.findByRole('button', { name: 'Text me a new link' }));
    const renewSaid = (await screen.findByTestId('new-link-sent')).textContent;
    first.unmount();
    renderAt('/o/new');
    await user.type(await screen.findByLabelText(/Mobile number the order was made for/), '9812340401');
    await user.type(screen.getByLabelText(/^Order reference/), '0A0A0A0A');
    await user.click(screen.getByRole('button', { name: 'Text me a new link' }));
    const findSaid = (await screen.findByTestId('new-link-sent')).textContent;
    expect(findSaid).toBe(renewSaid);
    // It never says whether an order, a phone or a link exists.
    expect(findSaid).not.toMatch(/found|not found|no order|wrong/i);
  });

  test('the_find_page_needs_no_link_and_no_session', async () => {
    const s = deadLinkServer();
    renderAt('/o/new');
    await screen.findByLabelText(/Mobile number the order was made for/);
    expect(s.calls).toHaveLength(0);
  });

  test('new_link_page_is_axe_clean', async () => {
    deadLinkServer();
    const { container } = renderAt('/o/new');
    await screen.findByLabelText(/Mobile number the order was made for/);
    await expectNoAxeViolations(container);
  });
});

describe('results need the RESULT link (W-9)', () => {
  test('result_link_required_page_offers_a_new_link', async () => {
    // A CHOICE-link session meets 403 RESULT_LINK_REQUIRED. Its own link still opens, so "renew" would send nothing
    // (backend self_link.renew: unless a link is live); "find" sends a RESULT link — the reference is the order's own.
    const user = userEvent.setup();
    const order = patientOrder({ status: 'COMPLETED', results_available: true, can_choose_lab: false,
      can_decide_later: false, can_cancel: false });
    const s = fakeServer({
      'GET /api/v1/patient/order': () => json(200, order),
      'GET /api/v1/patient/order/results': () => refusal(403, 'RESULT_LINK_REQUIRED', 'Open the results link'),
      [FIND]: ACCEPTED, [RENEW]: ACCEPTED,
    });
    storePatientSession();
    renderAt('/o');
    expect(await screen.findByRole('heading', { name: 'Open your results link' })).toBeInTheDocument();
    const box = screen.getByRole('region', { name: 'Open your results link' });
    await user.type(within(box).getByLabelText(/Mobile number the order was made for/), '9812340401');
    await user.click(within(box).getByRole('button', { name: 'Text me a new link' }));
    expect(await within(box).findByText(SENT)).toBeInTheDocument();
    expect(s.called(FIND)[0]!.body).toEqual({ phone: '+919812340401', short_ref: order.short_ref });
    expect(s.called(RENEW)).toHaveLength(0);
  });
});

describe('who ordered, in the API\'s words (B2)', () => {
  function openOrder(order: Schemas['PatientOrderOut'], extra: Record<string, Handler> = {}) {
    storePatientSession();
    fakeServer({ 'GET /api/v1/patient/order': () => json(200, order), ...extra });
    return renderAt('/o');
  }

  test('header_uses_ordered_by_text', async () => {
    openOrder(patientOrder({ ordered_by_text: 'Ordered by Dr. Meera Iyer' }));
    expect(await screen.findByText('Ordered by Dr. Meera Iyer')).toBeInTheDocument();
    expect(screen.getByText('Questions about this order? Ask your clinic.')).toBeInTheDocument();
  });

  test('adult_relative_wording_rendered_from_the_api', async () => {
    openOrder(patientOrder({ doctor_name: null, clinic_name: null, ordered_through: 'Health Sathi',
      for_adult_relative: true, ordered_by_text: 'Ordered for you by a family member through Health Sathi',
      ask_about_text: 'the family member who ordered this for you through Health Sathi',
      consent_basis_text: 'A family member placed this order for you through Health Sathi and said that you agreed to these tests.' }));
    expect(await screen.findByText('Ordered for you by a family member through Health Sathi')).toBeInTheDocument();
    expect(screen.getByText(
      'Questions about this order? Ask the family member who ordered this for you through Health Sathi.')).toBeInTheDocument();
    // Never "the app you ordered through" / "Ordered through" to someone who ordered nothing.
    expect(document.body.textContent).not.toMatch(/you ordered through|^Ordered through/);
  });

  test('consent_basis_line_on_order_and_results_pages', async () => {
    const basis = 'A parent or guardian placed this order for a child through Health Sathi.';
    const order = patientOrder({ status: 'REPORT_READY', results_available: true, can_choose_lab: false,
      can_decide_later: false, can_cancel: false, ordered_through: 'Health Sathi', doctor_name: null,
      clinic_name: null, ordered_by_text: 'Ordered through Health Sathi', consent_basis_text: basis });
    openOrder(order, {
      'GET /api/v1/patient/order/results': () => json(200, apiShaped({ order_id: order.id, status: 'REPORT_READY',
        tests_reported: ['CBC'], tests_pending: [], tests_not_performed: [], complete: false, critical_notice: null,
        reports: [{ id: 'aaaaaaaa-0000-4000-8000-0000000000c1', version: 1, tests: ['CBC'], critical: false,
          created_at: '2026-12-03T08:35:00Z', values: [patientValue({ test_code: 'CBC' })], correction: null,
          corrected_later: [] }], patient: PATIENT_HEADER, test_names: PATIENT_TEST_NAMES } satisfies Schemas['PatientResultsOut'])),
      'GET /api/v1/patient/order/abha': () => json(200, { can_add: false, reason: 'NO_ABHA_NUMBER', question: null,
        decision: null, recorded_at: null, publish_status: null, message: 'No ABHA.', abha_mask: null,
        abha_address_mask: null, abha_verified: false } satisfies Schemas['AbhaOut']),
    });
    await screen.findByRole('heading', { name: 'Your results' });
    expect(screen.getByTestId('consent-basis-order')).toHaveTextContent(basis);
    expect(screen.getByTestId('consent-basis-results')).toHaveTextContent(basis);
  });

  test('no_consent_line_for_a_clinic_order', async () => {
    openOrder(patientOrder());
    await screen.findByText('Ordered by Dr Asha Rao');
    expect(screen.queryByTestId('consent-basis-order')).toBeNull();
  });

  test('get_new_link_text_is_not_shown_on_the_live_page_that_has_no_such_button', async () => {
    // Web review r2 (Z-9, UX2-14): the API's sentence names "Text me a new link", which only the page of a link that no
    // longer opens has; the live page says where that button is and whom to ask instead (ask_about_text).
    const said = 'To get a new link, press "Text me a new link" on your order page, or open Health Sathi to get a new link.';
    openOrder(patientOrder({ get_new_link_text: said, ask_about_text: 'the app you ordered through' }));
    expect(await screen.findByText(/If this link stops working later, open it anyway/)).toHaveTextContent(
      'Or ask the app you ordered through for a new link.');
    expect(screen.queryByText(said)).toBeNull();
  });

  test('order_page_with_the_b2_wording_is_axe_clean', async () => {
    const { container } = openOrder(patientOrder({ consent_basis_text: 'You placed this order for yourself through Health Sathi.' }));
    await screen.findByText('Ordered by Dr Asha Rao');
    await waitFor(() => expect(screen.getByTestId('consent-basis-order')).toBeInTheDocument());
    await expectNoAxeViolations(container);
  });
});
