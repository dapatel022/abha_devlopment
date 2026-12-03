/** Web review round 1 — the patient's door: UX-15, UX-19, UX-20, UX-21, API-27, API-29, API-30, SEC-9, Y-5. */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, describe, expect, test, vi } from 'vitest';
import { resetServerClock } from '../../api/client';
import type { Schemas } from '../../api/types';
import { CHALLENGE, LINK, MASK, PSESSION, PATIENT_HEADER, arriveWithLink, patientOrder, storePatientSession } from '../../test/patient';
import { renderAt } from '../../test/render';
import { fakeServer, json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); resetServerClock(); window.history.replaceState(null, '', '/'); });

function door(over: Record<string, Handler> = {}) {
  return fakeServer({
    'POST /api/v1/patient-links/peek': () => json(200, { phone_mask: MASK,
      expires_at: '2026-12-05T08:35:00Z' } satisfies Schemas['LinkPeek']),
    'POST /api/v1/patient-links/otp': () => json(202, { challenge_id: CHALLENGE,
      expires_in_seconds: 180 } satisfies Schemas['CodeSent']),
    'POST /api/v1/patient-links/verify': () => json(200, { access_token: PSESSION,
      expires_at: new Date(Date.now() + 30 * 60_000).toISOString() } satisfies Schemas['PatientSessionOut']),
    'GET /api/v1/patient/order': () => json(200, patientOrder()),
    ...over,
  });
}

describe('the code step', () => {
  test('code_field_gets_focus_after_send_and_says_the_real_minutes', async () => {
    const user = userEvent.setup();
    door();
    arriveWithLink();
    renderAt('/o');
    await user.click(await screen.findByRole('button', { name: 'Send me the code' }));
    await waitFor(() => expect(screen.getByLabelText(/6-digit code/)).toHaveFocus());
    // API-27 / UX-19: the code's life comes from the API (180 s = 3 minutes), not a fixed "5 minutes".
    expect(screen.getByText(/It works for 3 minutes/)).toBeInTheDocument();
    expect(document.title).toBe('Your test order — Health Order Network');
  });

  test('a_pasted_code_with_a_space_keeps_its_six_digits', async () => {
    const user = userEvent.setup();
    const server = door();
    arriveWithLink();
    renderAt('/o');
    await user.click(await screen.findByRole('button', { name: 'Send me the code' }));
    const input = await screen.findByLabelText(/6-digit code/);
    await user.click(input);
    await user.paste('123 456');
    await user.click(screen.getByRole('button', { name: 'Open my order' }));
    await waitFor(() => expect(server.called('POST /api/v1/patient-links/verify')).toHaveLength(1));
    expect((server.called('POST /api/v1/patient-links/verify')[0]!.body as { code: string }).code).toBe('123456');
  });

  test('ended_visit_sends_a_new_code_in_one_press', async () => {
    // UX-20: "Send me the code" on "Your visit has ended" sends the code; no second press.
    const user = userEvent.setup();
    const server = door();
    storePatientSession({ expiresAt: new Date(Date.now() + 1000).toISOString() });
    renderAt('/o');
    expect(await screen.findByRole('heading', { name: 'Your visit has ended' }, { timeout: 4000 })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Send me the code' }));
    await waitFor(() => expect(server.called('POST /api/v1/patient-links/otp')).toHaveLength(1));
    expect(await screen.findByLabelText(/6-digit code/)).toBeInTheDocument();
  });

  test('a_422_on_peek_is_not_found', async () => {
    door({ 'POST /api/v1/patient-links/peek': () => refusal(422, 'VALIDATION_ERROR', 'bad') });
    arriveWithLink();
    renderAt('/o');
    expect(await screen.findByRole('heading', { name: 'This link cannot be opened' })).toBeInTheDocument();
  });

  test.each([404, 410])('a_%s_from_the_code_step_checks_the_link_again', async (status) => {
    const user = userEvent.setup();
    const server = door({ 'POST /api/v1/patient-links/otp': () => refusal(status, 'LINK_GONE', 'gone') });
    arriveWithLink();
    renderAt('/o');
    await user.click(await screen.findByRole('button', { name: 'Send me the code' }));
    await waitFor(() => expect(server.called('POST /api/v1/patient-links/peek')).toHaveLength(2));
  });
});

describe('the visit', () => {
  test('visit_survives_a_phone_clock_31_minutes_fast', async () => {
    // Y-5 / API-5: the visit's end is judged on SERVER time (the Date header), not the phone's clock.
    const user = userEvent.setup();
    const real = Date.now();
    vi.useFakeTimers({ now: real + 31 * 60_000, shouldAdvanceTime: true, toFake: ['Date'] });
    const dated = (r: Response) => { r.headers.set('Date', new Date(real).toUTCString()); return r; };
    door({
      'POST /api/v1/patient-links/peek': () => dated(json(200, { phone_mask: MASK,
        expires_at: '2026-12-05T08:35:00Z' } satisfies Schemas['LinkPeek'])),
      'POST /api/v1/patient-links/otp': () => dated(json(202, { challenge_id: CHALLENGE,
        expires_in_seconds: 300 } satisfies Schemas['CodeSent'])),
      'POST /api/v1/patient-links/verify': () => dated(json(200, { access_token: PSESSION,
        expires_at: new Date(real + 30 * 60_000).toISOString() } satisfies Schemas['PatientSessionOut'])),
      'GET /api/v1/patient/order': () => dated(json(200, patientOrder())),
    });
    arriveWithLink();
    renderAt('/o');
    await user.click(await screen.findByRole('button', { name: 'Send me the code' }));
    await user.type(await screen.findByLabelText(/6-digit code/), '123456');
    await user.click(screen.getByRole('button', { name: 'Open my order' }));
    expect(await screen.findByText('Complete blood count')).toBeInTheDocument();
    await act(async () => { await new Promise((r) => setTimeout(r, 300)); });
    // kills: the end judged on Date.now() (the phone 31 min fast would end the visit at once).
    expect(screen.queryByRole('heading', { name: 'Your visit has ended' })).toBeNull();
    expect(screen.getByText('Complete blood count')).toBeInTheDocument();
  });

  test('scrolling_counts_as_activity_for_the_restore_rule', async () => {
    // API-29: the restore clock counts what the idle limit counts (scroll too).
    door();
    storePatientSession({ lastActivityAt: Date.now() - 60_000 });
    renderAt('/o');
    await screen.findByText('Complete blood count');
    act(() => { fireEvent.scroll(window); });
    const stored = JSON.parse(sessionStorage.getItem('onp.session') ?? '{}') as { lastActivityAt: number };
    expect(Date.now() - stored.lastActivityAt).toBeLessThan(5000);
  });

  test('a_page_restored_from_the_back_forward_cache_forgets_the_patient', async () => {
    // SEC-9: pageshow with persisted = a back/forward restore: the W-2 rule applies at once.
    door();
    storePatientSession();
    renderAt('/o');
    await screen.findByText('Complete blood count');
    const event = new Event('pageshow');
    Object.defineProperty(event, 'persisted', { value: true });
    act(() => { window.dispatchEvent(event); });
    expect(sessionStorage.getItem('onp.session')).toBeNull();
    expect(screen.queryByText('Complete blood count')).toBeNull();
  });
});

describe('the shared-phone idle end', () => {
  // The patient chunk is loaded once with REAL timers (its lazy import does not finish under fake time).
  beforeAll(async () => { await import('../../areas/patient/PatientArea'); }, 120_000);

  test('a_warning_comes_a_minute_before_the_visit_ends', async () => {
    // UX-21: the 10-minute end on a results page warns first, with a way to stay.
    vi.useFakeTimers({ shouldAdvanceTime: false });
    const order = patientOrder({ status: 'COMPLETED', results_available: true, can_choose_lab: false,
      can_decide_later: false, can_cancel: false });
    door({
      'GET /api/v1/patient/order': () => json(200, order),
      'GET /api/v1/patient/order/results': () => json(200, { order_id: order.id, status: 'COMPLETED', tests_reported: [],
        tests_pending: [], tests_not_performed: [], complete: true, reports: [], critical_notice: null, patient: PATIENT_HEADER, test_names: {} } satisfies Schemas['PatientResultsOut']),
    });
    storePatientSession({ expiresAt: new Date(Date.now() + 60 * 60_000).toISOString() });
    renderAt('/o');
    for (let i = 0; i < 300 && !screen.queryByRole('heading', { name: 'Your results' }); i += 1) {
      await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    }
    await act(async () => { await vi.advanceTimersByTimeAsync(9 * 60_000 + 2000); });
    const warn = screen.getByRole('alertdialog');
    expect(warn).toHaveTextContent(/closes in/i);
    const stay = screen.getByRole('button', { name: 'Stay on this page' });
    expect(stay).toHaveFocus();
    act(() => { fireEvent.click(stay); });
    expect(screen.queryByRole('alertdialog')).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(5 * 60_000); });
    expect(screen.getByRole('heading', { name: 'Your results' })).toBeInTheDocument();
    expect(sessionStorage.getItem('onp.link')).not.toBeNull();
    expect(LINK).toBeTruthy();
  });
});
