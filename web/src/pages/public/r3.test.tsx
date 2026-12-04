/**
 * Web review round 3 — the back/forward cache (ruling AA-6; SEC3-1) and the patient's wording on a family order (UX3-11).
 * The page-hide events are dispatched WITHOUT act(): what is asserted is the DOM at the moment the handler returns —
 * a browser freezes the page right after `pagehide`, so nothing queued for later reaches the screen (DONT-DO).
 */
import { act, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { PATIENT_HEADER, PATIENT_TEST_NAMES, apiShaped, patientOrder, patientValue, storePatientSession } from '../../test/patient';
import { renderAt } from '../../test/render';
import { fakeServer, json } from '../../test/server';

afterEach(() => {
  vi.unstubAllGlobals(); sessionStorage.clear(); document.documentElement.style.visibility = '';
});

const CLAIM_TOKEN = 'oni_ClaimTestToken_abcdefghijklmnop12';
const PEEK = 'POST /api/v1/public/api-key-claims/peek';
const COLLECT = 'POST /api/v1/public/api-key-claims/collect';
const KEY = 'onk_live_SecretKeyValue_ZZZ_never_twice';

function transition(type: 'pagehide' | 'pageshow', persisted: boolean): void {
  const e = new Event(type) as Event & { persisted: boolean };
  Object.defineProperty(e, 'persisted', { value: persisted });
  window.dispatchEvent(e);              // deliberately NOT inside act(): the handler itself must change the screen
}

async function frames(): Promise<void> {
  await act(async () => { await new Promise((r) => { requestAnimationFrame(() => requestAnimationFrame(() => r(null))); }); });
}

async function showKey() {
  const user = userEvent.setup();
  fakeServer({
    [PEEK]: () => json(200, { key_name: 'ehr production', expires_at: '2026-12-05T08:35:00Z',
      destination_mask: '******0101' } satisfies Schemas['KeyClaimPeek']),
    [COLLECT]: () => json(201, { id: 'aaaaaaaa-0000-4000-8000-0000000000aa', key: KEY, key_prefix: 'onk_live_Sec',
      created_at: '2026-12-03T08:35:00Z' } satisfies Schemas['ApiKeyIssued']),
  });
  renderAt(`/claim-key#${CLAIM_TOKEN}`);
  await user.click(await screen.findByRole('button', { name: 'Show the key now (only once)' }));
  expect(await screen.findByText(KEY)).toBeInTheDocument();
}

describe('AA-6 (SEC3-1): the key leaves the screen before the page is frozen', () => {
  test('claim_key_is_gone_from_the_dom_synchronously_on_pagehide', async () => {
    await showKey();
    transition('pagehide', true);
    // At once — no await, no act: the cached page holds no key and says so.
    expect(document.body.textContent).not.toContain(KEY);
    expect(document.body.textContent).toContain('The key is no longer shown on this page');
  });

  test('restored_page_is_hidden_until_rerendered', async () => {
    await showKey();
    transition('pagehide', true);
    expect(document.documentElement.style.visibility).toBe('hidden');
    transition('pageshow', true);
    await frames();
    expect(document.documentElement.style.visibility).toBe('');
    expect(document.body.textContent).not.toContain(KEY);
  });

  test('a_plain_page_hide_never_hides_the_page', async () => {
    // Guard: a reload or close (persisted false) is not a trip into the cache.
    await showKey();
    transition('pagehide', false);
    expect(document.documentElement.style.visibility).toBe('');
  });

  test('a_patient_results_page_is_hidden_as_it_enters_the_cache', async () => {
    storePatientSession();
    const order = patientOrder({ status: 'COMPLETED', results_available: true, can_choose_lab: false, can_decide_later: false,
      can_cancel: false });
    fakeServer({
      'GET /api/v1/patient/order': () => json(200, order),
      'GET /api/v1/patient/order/results': () => json(200, apiShaped({ order_id: order.id, status: 'COMPLETED',
        tests_reported: ['K'], tests_pending: [], tests_not_performed: [], complete: true, critical_notice: null,
        patient: PATIENT_HEADER, test_names: PATIENT_TEST_NAMES, reports: [{ id: 'aaaaaaaa-0000-4000-8000-0000000000r1',
          version: 1, tests: ['K'], critical: false, created_at: '2026-12-02T08:35:00Z', correction: null, corrected_later: [],
          values: [patientValue({ test_code: 'K', value_quantity: '4.1', unit: 'mmol/L', flag: 'NORMAL' })] }] })),
      'GET /api/v1/patient/order/abha': () => json(200, { can_add: false, reason: 'NO_ABHA_NUMBER', question: null,
        decision: null, recorded_at: null, publish_status: null, message: 'No ABHA.', abha_mask: null,
        abha_address_mask: null, abha_verified: false } satisfies Schemas['AbhaOut']),
    });
    renderAt('/o');
    expect(await screen.findByText(/4\.1/)).toBeInTheDocument();
    transition('pagehide', true);
    expect(document.documentElement.style.visibility).toBe('hidden');
  });
});

describe('UX3-11: the patient page never sends the patient to a doctor a family order does not have', () => {
  test('an_unflagged_value_on_a_family_order_says_ask_a_doctor', async () => {
    storePatientSession();
    const order = patientOrder({ status: 'COMPLETED', results_available: true, can_choose_lab: false, can_decide_later: false,
      can_cancel: false, doctor_name: null, clinic_name: null, ordered_through: 'Family App', ordered_by_text: 'Ordered through Family App', ask_about_text: 'Family App' });
    fakeServer({
      'GET /api/v1/patient/order': () => json(200, order),
      'GET /api/v1/patient/order/results': () => json(200, apiShaped({ order_id: order.id, status: 'COMPLETED',
        tests_reported: ['K'], tests_pending: [], tests_not_performed: [], complete: true, critical_notice: null,
        patient: PATIENT_HEADER, test_names: PATIENT_TEST_NAMES, reports: [{ id: 'aaaaaaaa-0000-4000-8000-0000000000r1',
          version: 1, tests: ['K'], critical: false, created_at: '2026-12-02T08:35:00Z', correction: null, corrected_later: [],
          values: [patientValue({ test_code: 'K', value_quantity: '7.2', unit: 'mmol/L', reference_low: '3.5',
            reference_high: '5.0', flag: null })] }] })),
      'GET /api/v1/patient/order/abha': () => json(200, { can_add: false, reason: 'NO_ABHA_NUMBER', question: null,
        decision: null, recorded_at: null, publish_status: null, message: 'No ABHA.', abha_mask: null,
        abha_address_mask: null, abha_verified: false } satisfies Schemas['AbhaOut']),
    });
    renderAt('/o');
    expect(await screen.findByText('The lab did not mark this value — ask a doctor what it means.')).toBeInTheDocument();
    expect(screen.queryByText(/ask your doctor/)).toBeNull();
  });
});
