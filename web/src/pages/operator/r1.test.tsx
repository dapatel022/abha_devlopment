/** Web review round 1 — operator pages (Y-2, Y-3, Y-7, Y-13, UX-11..13, UX-24..26, API-15..24). */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { OperatorCriticalAlerts, AbdmStatus, AbdmRequests, AbdmCallbacks, AbdmLabs, AbdmLinkedThenWithdrawn, AbdmDeclinedAfterLink, AbdmRequestStatus, AbdmRequestRow } from '../../api/admin-types';
import type { Schemas } from '../../api/types';
import { CLINIC_ID, LAB_ID, LAB_SUMMARY, memberRow, memberView, operatorServer } from '../../test/operator';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';
import type { Op } from '../../text/operator';

afterEach(() => { vi.unstubAllGlobals(); });
type U = ReturnType<typeof userEvent.setup>;
const dlg = () => screen.getByRole('dialog');

const DOCTOR: Op['DoctorOut'] = { id: 'd0000000-0000-4000-8000-0000000000d1', full_name: 'Dr Meera Iyer', council: 'SMC-KA',
  registration_number: 'KA-123', hpr_id: null, verification_status: 'PENDING' as const, is_active: true, has_login: false,
  created_at: '2026-12-01T05:00:00Z' };
const MEMBER_EV: Op['EvidenceOut'] = { id: 'e0000000-0000-4000-8000-000000000001', kind: 'CE_REGISTRATION' as const, document_name: 'ce.pdf',
  content_type: 'application/pdf', size_bytes: 100, sha256: null, created_at: '2026-12-01T05:00:00Z', doctor_id: null,
  added_by_actor_type: 'DASHBOARD_USER', source: 'MEMBER' as const };
const DOCTOR_EV: Op['EvidenceOut'] = { ...MEMBER_EV, id: 'e0000000-0000-4000-8000-000000000002', kind: 'MEDICAL_COUNCIL_REGISTRATION' as const,
  document_name: 'council.pdf', doctor_id: DOCTOR.id };
const PAYMENT_ID = 'aa000000-0000-4000-8000-0000000000a1';
const PAYMENT: Op['PaymentOut'] = { payment_id: PAYMENT_ID, lab_id: LAB_ID, amount_paise: 11788200, method: 'UPI', payment_kind: 'PAYMENT',
  received_on: '2026-12-02', reference: 'UPI-REF-77', reversal_reason: null, reverses_payment_id: null,
  tds_financial_year: null, tds_quarter: null };

function clinic(view = memberView({ doctors: [DOCTOR], evidence: [MEMBER_EV, DOCTOR_EV] }, { id: CLINIC_ID, kind: 'CLINIC',
  legal_name: 'Sunrise Clinic', verification_status: 'PENDING' }), extra: Record<string, Handler> = {}) {
  return operatorServer({ [`GET /api/v1/admin/members/${CLINIC_ID}`]: () => json(200, view), ...extra });
}

describe('evidence (Y-2)', () => {
  test('doctor_approve_sends_that_doctors_evidence_ids', async () => {
    const user = userEvent.setup();
    const base = `/api/v1/admin/members/${CLINIC_ID}/doctors/${DOCTOR.id}`;
    const server = clinic(undefined, { [`POST ${base}/verification`]: (c) => {
      const ids = (c.body as { evidence_ids?: string[] }).evidence_ids ?? [];
      return ids.length === 0 ? refusal(409, 'EVIDENCE_REQUIRED', 'Evidence of this doctor is needed')
        : json(200, { ...DOCTOR, verification_status: 'APPROVED' } satisfies Op['DoctorOut']);
    } });
    renderAt(`/operator/members/${CLINIC_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Approve Dr Meera Iyer' }));
    // Only THAT doctor's evidence is offered (never the member's own rows).
    expect(within(dlg()).getByRole('checkbox', { name: /council\.pdf/ })).toBeInTheDocument();
    expect(within(dlg()).queryByRole('checkbox', { name: /ce\.pdf/ })).toBeNull();
    await user.click(within(dlg()).getByRole('checkbox', { name: /council\.pdf/ }));
    await user.type(within(dlg()).getByLabelText(/^Note for the record/), 'Council register checked');
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    await waitFor(() => expect(server.called(`POST ${base}/verification`)).toHaveLength(1));
    expect(server.called(`POST ${base}/verification`)[0]!.body).toEqual({ decision: 'APPROVE', note: 'Council register checked',
      evidence_ids: [DOCTOR_EV.id], profile_version: 7 });
  });

  test('member_decision_lists_only_member_evidence', async () => {
    clinic();
    renderAt(`/operator/members/${CLINIC_ID}`);
    const evidence = (await screen.findByRole('heading', { name: 'Evidence' })).closest('section')!;
    expect(within(evidence).getByRole('checkbox', { name: /ce\.pdf/ })).toBeInTheDocument();
    // kills: doctor-scoped rows ticked in the member decision (the API answers 409 for them).
    expect(within(evidence).queryByRole('checkbox', { name: /council\.pdf/ })).toBeNull();
  });

  test('operator_records_hpr_lookup_evidence', async () => {
    const user = userEvent.setup();
    let added = false;
    const server = clinic(undefined, {
      [`POST /api/v1/admin/members/${CLINIC_ID}/evidence`]: () => { added = true; return json(201, { ...DOCTOR_EV,
        id: 'e0000000-0000-4000-8000-000000000003', kind: 'HPR_LOOKUP', document_name: 'HPR look-up 3 Dec', source: 'OPERATOR' } satisfies Op['EvidenceOut']); },
    });
    renderAt(`/operator/members/${CLINIC_ID}`);
    const box = (await screen.findByRole('heading', { name: 'Record evidence the network gathered' })).closest('section')!;
    await user.selectOptions(within(box).getByLabelText(/^Kind of evidence/), 'HPR_LOOKUP');
    await user.selectOptions(within(box).getByLabelText(/^Which doctor/), DOCTOR.id);
    const file = new File(['%PDF-1.4 lookup'], 'hpr.pdf', { type: 'application/pdf' });
    await user.upload(within(box).getByLabelText(/^The file you kept/), file);
    await user.clear(within(box).getByLabelText(/^Name of the document/));
    await user.type(within(box).getByLabelText(/^Name of the document/), 'HPR look-up 3 Dec');
    await user.click(within(box).getByRole('button', { name: 'Record the evidence' }));
    await waitFor(() => expect(added).toBe(true));
    const call = server.called(`POST /api/v1/admin/members/${CLINIC_ID}/evidence`)[0]!;
    expect(call.body).toMatchObject({ kind: 'HPR_LOOKUP', doctor_id: DOCTOR.id, document_name: 'HPR look-up 3 Dec',
      content_type: 'application/pdf', size_bytes: file.size });
    expect(call.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
    // Read again (the evidence bumps the profile version).
    await waitFor(() => expect(server.called(`GET /api/v1/admin/members/${CLINIC_ID}`)).toHaveLength(2));
  });
});

describe('keys rotate after a success (Y-3)', () => {
  test('second_identical_invite_after_success_uses_a_new_key', async () => {
    const user = userEvent.setup();
    const server = operatorServer({
      'GET /api/v1/admin/members': () => json(200, { items: [], next_after: null } satisfies Op['MemberPage']),
      'POST /api/v1/admin/invites': () => json(201, { invite_id: 'i1', member_id: LAB_ID, destination_mask: '98xxxxxx77',
        expires_at: '2026-12-05T08:35:00Z' } satisfies Op['InviteIssued']),
    });
    renderAt('/operator/members');
    const box = (await screen.findByRole('heading', { name: 'Invite a new member' })).closest('section')!;
    for (let i = 0; i < 2; i += 1) {
      await user.type(within(box).getByLabelText(/^Legal name/), 'Lotus Clinic');
      await user.type(within(box).getByLabelText(/^Mobile number or email address/), '9876500001');
      await user.click(within(box).getByRole('button', { name: 'Send the invitation' }));
      await waitFor(() => expect(server.called('POST /api/v1/admin/invites')).toHaveLength(i + 1));
    }
    const [a, b] = server.called('POST /api/v1/admin/invites');
    expect(a!.body).toEqual(b!.body);
    // kills: the key kept after a success (the second invite silently replayed — no text sent).
    expect(a!.headers.get('Idempotency-Key')).not.toBe(b!.headers.get('Idempotency-Key'));
  });
});

describe('confirmations name what they act on (Y-7)', () => {
  test('decision_asks_first_and_names_the_member', async () => {
    const user = userEvent.setup();
    const server = operatorServer({
      [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, { verification_status: 'PENDING' })),
      [`POST /api/v1/admin/members/${LAB_ID}/verification`]: () => json(200, memberRow(LAB_ID, 'Hill Diagnostics')),
    });
    renderAt(`/operator/members/${LAB_ID}`);
    await user.click(await screen.findByRole('radio', { name: 'Approve' }));
    await user.type(screen.getByLabelText(/Note for the record/), 'Registration checked');
    await user.click(screen.getByRole('button', { name: 'Record the decision' }));
    expect(dlg()).toHaveTextContent('Hill Diagnostics');
    expect(dlg()).toHaveTextContent(LAB_ID);
    expect(dlg()).toHaveTextContent(/Approve/);
    expect(server.called(`POST /api/v1/admin/members/${LAB_ID}/verification`)).toHaveLength(0);
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, record it' }));
    await waitFor(() => expect(server.called(`POST /api/v1/admin/members/${LAB_ID}/verification`)).toHaveLength(1));
    // API-16: the success is said after the re-read.
    expect(await screen.findByText(/Decision recorded/)).toBeInTheDocument();
  });

  test('a_note_of_two_characters_is_refused_in_our_words', async () => {
    // API-21
    const user = userEvent.setup();
    const server = operatorServer({
      [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, { verification_status: 'PENDING' })),
    });
    renderAt(`/operator/members/${LAB_ID}`);
    await user.click(await screen.findByRole('radio', { name: 'Approve' }));
    await user.type(screen.getByLabelText(/Note for the record/), 'ok');
    await user.click(screen.getByRole('button', { name: 'Record the decision' }));
    expect(await screen.findByText('Write at least 3 characters.')).toBeInTheDocument();
    expect(server.called(`POST /api/v1/admin/members/${LAB_ID}/verification`)).toHaveLength(0);
  });

  test('already_suspended_explained_inside_the_dialog', async () => {
    const user = userEvent.setup();
    operatorServer({
      [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView()),
      [`POST /api/v1/admin/members/${LAB_ID}/suspend`]: () => refusal(409, 'ALREADY_SUSPENDED', 'Already suspended'),
    });
    renderAt(`/operator/members/${LAB_ID}`);
    await user.selectOptions(await screen.findByLabelText(/^Reason/), 'COMPLAINT');
    await user.click(screen.getByRole('button', { name: 'Suspend this member' }));
    expect(dlg()).toHaveTextContent('Hill Diagnostics');
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    expect(await within(dlg()).findByRole('alert')).toHaveTextContent(/already suspended/i);
  });

  test('unsuspend_waits_for_the_money_and_names_the_stage_in_words', async () => {
    // UX-24, API-23
    const user = userEvent.setup();
    let release: () => void = () => undefined;
    operatorServer({
      [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, { suspended: true, suspension_reason: 'NON_PAYMENT' })),
      [`GET /api/v1/admin/billing/labs/${LAB_ID}/summary`]: () => new Promise<Response>((ok) => {
        release = () => ok(json(200, { ...LAB_SUMMARY, billing_stage: 'PAST_GRACE' } satisfies Op['BillingSummaryOut'])); }),
    });
    renderAt(`/operator/members/${LAB_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Lift the suspension' }));
    expect(within(dlg()).getByRole('button', { name: 'Yes, do it' })).toBeDisabled();
    act(() => release());
    const money = await within(dlg()).findByTestId('unsuspend-money');
    expect(money).toHaveTextContent('Past the grace period');
    expect(money).not.toHaveTextContent('PAST_GRACE');
    expect(within(dlg()).getByRole('button', { name: 'Yes, do it' })).toBeEnabled();
  });

  test('unsuspend_says_when_the_money_could_not_be_read', async () => {
    const user = userEvent.setup();
    operatorServer({
      [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, { suspended: true, suspension_reason: 'NON_PAYMENT' })),
      [`GET /api/v1/admin/billing/labs/${LAB_ID}/summary`]: () => refusal(503, 'X', 'down'),
    });
    renderAt(`/operator/members/${LAB_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Lift the suspension' }));
    expect(await within(dlg()).findByText(/could not be read/)).toBeInTheDocument();
  });

  test('unsuspend_rereads_and_the_banner_goes', async () => {
    // API-18 (mutant M12)
    const user = userEvent.setup();
    let suspended = true;
    operatorServer({
      [`GET /api/v1/admin/members/${CLINIC_ID}`]: () => json(200, memberView({}, { id: CLINIC_ID, kind: 'CLINIC', suspended,
        suspension_reason: suspended ? 'COMPLAINT' : null })),
      [`POST /api/v1/admin/members/${CLINIC_ID}/unsuspend`]: () => { suspended = false;
        return json(200, memberRow(CLINIC_ID, 'Sunrise Clinic', { kind: 'CLINIC' })); },
    });
    renderAt(`/operator/members/${CLINIC_ID}`);
    expect(await screen.findByText(/Suspended:/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Lift the suspension' }));
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    await waitFor(() => expect(screen.queryByText(/Suspended:/)).toBeNull());
  });

  test('critical_alert_confirm_names_the_order_and_needs_a_reason', async () => {
    // UX-12, UX-25
    const user = userEvent.setup();
    const ORDER = '0d000000-0000-4000-8000-0000000000bb';
    const server = operatorServer({
      'GET /api/v1/admin/critical-alerts': () => json(200, { items: [{ order_id: ORDER, kind: 'NO_DOCTOR', reason: 'UNREACHED',
        since: '2026-12-03T08:35:00Z' }] } satisfies OperatorCriticalAlerts),
    });
    renderAt('/operator/critical-alerts');
    await user.click(await screen.findByRole('button', { name: 'Patient contacted' }));
    expect(dlg()).toHaveTextContent(ORDER);
    await user.click(within(dlg()).getByRole('button', { name: 'Record it' }));
    expect(within(dlg()).getByText('Choose one of the reasons.')).toBeInTheDocument();
    expect(server.called(`POST /api/v1/admin/critical-alerts/${ORDER}/patient-contacted`)).toHaveLength(0);
  });

  test('wrong_abha_confirm_names_the_order_and_reason', async () => {
    const user = userEvent.setup();
    const ORDER = '0d000000-0000-4000-8000-0000000000cc';
    operatorServer({
      'GET /api/v1/admin/abdm/status': () => json(200, { enabled: false, environment: 'off', hosts: {}, clock_skew: false,
        host_db_clock_gap_seconds: 0, callback_token_verify: false, waiting_publications: 0, dropped_last_24h: {},
        requests: { QUEUED: 0, SENDING: 0, ACCEPTED: 0, ANSWERED: 0, DONE: 0, FAILED: 0,
        DROPPED_BY_GATE: 0, NO_ANSWER: 0, EXPIRED_THROTTLED: 0 } } satisfies AbdmStatus),
      // Web review r3 (UX3-10): the mark reads the order first.
      [`GET /api/v1/admin/orders/${ORDER}`]: () => json(200, { id: ORDER, short_ref: '0D000000', order_kind: 'LAB',
        status: 'COMPLETED', status_changed_at: '2026-12-03T05:00:00Z', created_at: '2026-12-02T05:00:00Z', door: 'DASHBOARD',
        attention: null, sender_member_id: ORDER, clinic_member_id: null, lab_member_id: null, critical_alert: null, sends: [],
        events: [] } satisfies Op['SupportOrder']),
    });
    renderAt('/operator/abdm');
    const box = (await screen.findByRole('heading', { name: /another person's/ })).closest('section')!;
    await user.type(within(box).getByLabelText(/^Order id/), ORDER);
    await user.selectOptions(within(box).getByLabelText(/^Reason/), 'PATIENT_REPORTED');
    await user.click(within(box).getByRole('button', { name: /Mark the ABHA as wrong/ }));
    await screen.findByRole('dialog');
    expect(dlg()).toHaveTextContent(ORDER);
    expect(dlg()).toHaveTextContent('The patient reported it');
  });

  test('catalogue_panel_needs_two_components', async () => {
    // API-21
    const user = userEvent.setup();
    const server = operatorServer({ 'GET /api/v1/catalogue/tests': () => json(200, { items: [],
      total: 0 } satisfies Schemas['CataloguePage']) });
    renderAt('/operator/catalogue');
    await user.type(await screen.findByLabelText(/^Code(?!s)/), 'LIPID');
    await user.type(screen.getByLabelText(/^Name/), 'Lipid profile');
    await user.type(screen.getByLabelText(/^Codes of the tests in this panel/), 'CHOL');
    await user.click(screen.getByRole('button', { name: 'Add the test' }));
    expect(await screen.findByText(/at least two component codes/)).toBeInTheDocument();
    expect(server.called('POST /api/v1/admin/catalogue/tests')).toHaveLength(0);
  });

  test('app_authorisation_needs_a_member_id', async () => {
    // API-21, Y-13
    const user = userEvent.setup();
    const server = clinic();
    renderAt(`/operator/members/${CLINIC_ID}`);
    const box = (await screen.findByRole('heading', { name: /authorised an app/ })).closest('section')!;
    await user.type(within(box).getByLabelText(/^App member id/), 'not-an-id');
    await user.click(within(box).getByRole('button', { name: /Record the authorisation/ }));
    expect(await within(box).findByText(/not a member id/)).toBeInTheDocument();
    expect(server.called('POST /api/v1/admin/app-authorisations')).toHaveLength(0);
  });

  test('a_member_page_with_a_bad_id_reads_nothing', async () => {
    // Y-13: a typed address with ../ or junk is never sent.
    const server = operatorServer({});
    renderAt('/operator/members/not-a-uuid');
    expect(await screen.findByText('Page not found')).toBeInTheDocument();
    expect(server.calls.filter((c) => c.path.startsWith('/api/v1/admin/members'))).toHaveLength(0);
  });
});

describe('billing (Y-7, UX-11, UX-13, API-15, API-17, API-24, UX-26)', () => {
  const ST_ID = '57a7e000-0000-4000-8000-000000000001';
  const SUMMARY: Op['StatementSummaryOut'] = { statement_id: ST_ID, lab_id: LAB_ID, billing_month: '2026-11', document_kind: 'TAX_INVOICE',
    invoice_no: 'ONN/26-27/0007', issued_on: '2026-12-01', due_on: '2026-12-16', total_paise: 117882 };
  const STATEMENT: Op['StatementOut'] = { ...SUMMARY, billing_plan: 'STANDARD', price_list_version: 2, trial: false, reverse_charge: false,
    sac_code: '998319', place_of_supply_state: 'KA', place_of_supply_code: '29',
    supplier: { name: 'Order Network – TEST ONLY', address: '1 Test Road', gstin: '29AAACN1234Q1Z6', state: 'KA' },
    recipient: { name: 'Hill Diagnostics', address: '5 Hill Road', gstin: null, state: 'KA' },
    lines: [{ item: 'PLAN_MONTHLY', description: 'Standard plan', quantity: 1, unit_paise: 99900, amount_paise: 99900 }],
    taxable_paise: 99900, cgst_rate_bp: 900, cgst_paise: 8991, sgst_rate_bp: 900, sgst_paise: 8991, igst_rate_bp: 0,
    igst_paise: 0, credit_notes: [{ credit_note_no: 'ONN/CN/26-27/0001', credit_note_kind: 'WAIVER', issued_on: '2026-12-02',
      taxable_paise: 8475, cgst_paise: 763, sgst_paise: 762, igst_paise: 0, round_off_paise: 0, total_paise: 10000 }] };
  const PRICE: Op['PriceListOut'] = { price_list_version: 2, effective_from: '2026-12', loaded_at: '2026-11-28T05:00:00Z',
    standard_monthly_paise: 99900, api_monthly_paise: 299900, order_completed_paise: 0, api_order_paise: 500,
    abha_report_paise: 0, gst_rate_bp: 1800, sac_code: '998319', per_order_fee_enabled: false };
  function billing(extra: Record<string, Handler> = {}, statement: Op['StatementOut'] = STATEMENT) {
    return operatorServer({
      'GET /api/v1/admin/billing/price-lists': () => json(200, { items: [PRICE] } satisfies Op['PriceListsOut']),
      'GET /api/v1/admin/billing/statements': () => json(200, { items: [SUMMARY] } satisfies Op['StatementsOut']),
      [`GET /api/v1/admin/billing/statements/${ST_ID}`]: () => json(200, statement),
      'GET /api/v1/admin/billing/dues': () => json(200, { items: [] } satisfies Op['DuesOut']),
      [`GET /api/v1/admin/billing/labs/${LAB_ID}/summary`]: () => json(200, LAB_SUMMARY),
      [`GET /api/v1/admin/billing/labs/${LAB_ID}/tds-awaited`]: () => json(200, { items: [] } satisfies Op['TdsAwaitedListOut']),
      ...extra,
    });
  }

  test('month_fields_are_said_as_months', async () => {
    // API-15: a Month ("2026-12") is never "date not known".
    billing();
    renderAt('/operator/billing');
    const box = (await screen.findByRole('heading', { name: /Price lists/ })).closest('section')!;
    expect(await within(box).findByText('Dec 2026')).toBeInTheDocument();
    expect(box).not.toHaveTextContent('date not known');
  });

  test('summary_months_are_said_as_months', async () => {
    // UX-26
    billing({ [`GET /api/v1/admin/billing/labs/${LAB_ID}/summary`]: () => json(200, { ...LAB_SUMMARY,
      next_billing_plan: 'API', next_billing_plan_from: '2027-01', trial_until: '2027-03', next_price_list_version: 3,
      next_price_list_from: '2027-04' } satisfies Op['BillingSummaryOut']) });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const summary = await screen.findByTestId('lab-summary');
    expect(summary).toHaveTextContent('Jan 2027');
    expect(summary).toHaveTextContent('Mar 2027');
    expect(summary).toHaveTextContent('Apr 2027');
    expect(summary).not.toHaveTextContent(/2027-0[134]|date not known/);
  });

  test('issue_asks_first_and_restates_the_scope', async () => {
    const user = userEvent.setup();
    const server = billing({ 'POST /api/v1/admin/billing/statements/issue': () => json(200,
      { results: [] } satisfies Op['IssueResultsOut']) });
    renderAt('/operator/billing');
    const box = (await screen.findByRole('heading', { name: /Issue statements/ })).closest('section')!;
    fireEvent.change(within(box).getByLabelText(/^Up to and including the month/), { target: { value: '2026-11' } });
    await user.click(within(box).getByLabelText(/Also issue the current month/));
    await user.click(within(box).getByRole('button', { name: /^Issue/ }));
    expect(dlg()).toHaveTextContent(/every approved lab/i);
    expect(dlg()).toHaveTextContent('Nov 2026');
    expect(dlg()).toHaveTextContent(/still open/);
    expect(server.called('POST /api/v1/admin/billing/statements/issue')).toHaveLength(0);
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, issue them' }));
    await waitFor(() => expect(server.called('POST /api/v1/admin/billing/statements/issue')).toHaveLength(1));
  });

  test('waiver_restates_the_amount_before_issuing_and_shows_the_cap', async () => {
    const user = userEvent.setup();
    const url = `POST /api/v1/admin/billing/statements/${ST_ID}/waive`;
    const server = billing({ [url]: () => json(201, { credit_note_id: 'cn2', credit_note_no: 'ONN/CN/26-27/0002',
      credit_note_kind: 'WAIVER', against_statement_id: ST_ID, issued_on: '2026-12-03', taxable_paise: 12712,
      cgst_paise: 1144, sgst_paise: 1144, igst_paise: 0, round_off_paise: 0, total_paise: 15000 } satisfies Op['CreditNoteOut']) });
    renderAt('/operator/billing');
    await user.click(await screen.findByRole('button', { name: 'Open ONN/26-27/0007' }));
    const article = await screen.findByRole('article');
    // API-24: GST included and the most that can still be waived (total − credited = ₹1,078.82).
    expect(article).toHaveTextContent(/includes GST/);
    expect(article).toHaveTextContent('₹1,078.82');
    await user.type(within(article).getByLabelText(/^Amount in rupees/), '150');
    await user.selectOptions(within(article).getByLabelText(/^Reason/), 'GOODWILL');
    await user.click(within(article).getByRole('button', { name: 'Issue the waiver credit note' }));
    expect(dlg()).toHaveTextContent('₹150.00');
    expect(dlg()).toHaveTextContent('ONN/26-27/0007');
    expect(server.called(url)).toHaveLength(0);
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, issue it' }));
    await waitFor(() => expect(server.called(url)).toHaveLength(1));
  });

  test('no_waiver_on_a_statement_without_tax', async () => {
    billing({}, { ...STATEMENT, document_kind: 'STATEMENT', total_paise: 0, credit_notes: [] });
    const user = userEvent.setup();
    renderAt('/operator/billing');
    await user.click(await screen.findByRole('button', { name: 'Open ONN/26-27/0007' }));
    const article = await screen.findByRole('article');
    expect(within(article).queryByRole('button', { name: 'Issue the waiver credit note' })).toBeNull();
  });

  test('summary_rereads_after_waiver_and_plan', async () => {
    // API-17 (mutant M7)
    const user = userEvent.setup();
    const server = billing({
      [`POST /api/v1/admin/billing/labs/${LAB_ID}/plan`]: () => json(201, { assignment_id: 'p1', lab_id: LAB_ID,
        billing_plan: 'STANDARD', effective_from: '2027-01', trial_until: null, assigned_at: '2026-12-03T08:35:00Z' } satisfies Op['PlanAssignmentOut']),
    });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const box = (await screen.findByRole('heading', { name: 'Assign a plan' })).closest('section')!;
    await screen.findByTestId('lab-summary');
    const before = server.called(`GET /api/v1/admin/billing/labs/${LAB_ID}/summary`).length;
    await user.selectOptions(within(box).getByLabelText(/^Plan/), 'STANDARD');
    fireEvent.change(within(box).getByLabelText(/^From the month/), { target: { value: '2027-01' } });
    await user.type(within(box).getByLabelText(/^Reason for the record/), 'Agreed by phone');
    await user.click(within(box).getByRole('button', { name: 'Assign the plan' }));
    await waitFor(() => expect(server.called(`GET /api/v1/admin/billing/labs/${LAB_ID}/summary`).length).toBe(before + 1));
  });

  async function payment(user: U, amount: string, reference: string, on = '2026-12-02') {
    const box = (await screen.findByRole('heading', { name: 'Record money received' })).closest('section')!;
    if (amount) await user.type(within(box).getByLabelText(/^Amount in rupees/), amount);
    await user.selectOptions(within(box).getByLabelText(/^How it was paid/), 'UPI');
    if (reference) await user.type(within(box).getByLabelText(/^Reference/), reference);
    if (on) await user.type(within(box).getByLabelText(/^Received on/), on);
    await user.click(within(box).getByRole('button', { name: 'Record the payment' }));
    return box;
  }

  test('missing_date_and_reference_say_so', async () => {
    const user = userEvent.setup();
    const server = billing();
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const box = await payment(user, '100', '', '');
    expect(await within(box).findByText('Enter the bank, UPI or cheque reference.')).toBeInTheDocument();
    expect(within(box).getByText('Enter the date the money was received.')).toBeInTheDocument();
    expect(server.called(`POST /api/v1/admin/billing/labs/${LAB_ID}/payments`)).toHaveLength(0);
  });

  test('payment_reads_back_the_amount_before_sending', async () => {
    const user = userEvent.setup();
    const url = `POST /api/v1/admin/billing/labs/${LAB_ID}/payments`;
    const server = billing({ [url]: () => json(201, PAYMENT) });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    await payment(user, '117882', 'UPI-REF-77');
    expect(dlg()).toHaveTextContent('₹1,17,882.00');
    expect(dlg()).toHaveTextContent(/one lakh seventeen thousand eight hundred and eighty-two rupees/i);
    expect(dlg()).toHaveTextContent('UPI-REF-77');
    expect(dlg()).toHaveTextContent('2 Dec 2026');
    expect(server.called(url)).toHaveLength(0);
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, record it' }));
    await waitFor(() => expect(server.called(url)).toHaveLength(1));
  });

  test('reverse_refuses_an_id_that_is_not_a_uuid', async () => {
    // Y-13 / SEC-1: a pasted traversal never becomes another operator request.
    const user = userEvent.setup();
    billing();
    const fetchMock = vi.mocked(fetch);
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const box = (await screen.findByRole('heading', { name: 'Reverse a payment' })).closest('form')!;
    const before = fetchMock.mock.calls.length;
    await user.type(within(box).getByLabelText(/^Payment id/), `../../members/${LAB_ID}/unsuspend#`);
    await user.selectOptions(within(box).getByLabelText(/^Why/), 'ENTERED_IN_ERROR');
    await user.click(within(box).getByRole('button', { name: 'Reverse the payment' }));
    expect(await within(box).findByText(/not a payment id/)).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(fetchMock.mock.calls.length).toBe(before);
  });

  test('reversal_confirm_names_the_payment', async () => {
    const user = userEvent.setup();
    const url = `POST /api/v1/admin/billing/labs/${LAB_ID}/payments`;
    billing({ [url]: () => json(201, PAYMENT) });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    await payment(user, '117882', 'UPI-REF-77');
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, record it' }));
    const form = (await screen.findByRole('heading', { name: 'Reverse a payment' })).closest('form')!;
    await waitFor(() => expect(within(form).getByLabelText(/^Payment id/)).toHaveValue(PAYMENT_ID));
    await user.selectOptions(within(form).getByLabelText(/^Why/), 'ENTERED_IN_ERROR');
    await user.click(within(form).getByRole('button', { name: 'Reverse the payment' }));
    expect(dlg()).toHaveTextContent(PAYMENT_ID);
    expect(dlg()).toHaveTextContent('₹1,17,882.00');
    expect(dlg()).toHaveTextContent('Entered in error');
  });
});

describe('ABDM requests (API-19)', () => {
  test('send_again_only_where_the_route_accepts_it', async () => {
    const row = (id: string, op: string, status: AbdmRequestStatus, retryOf: string | null = null): AbdmRequestRow => ({ id, op, status, facility_id: null,
      order_id: null, attempts: 1, http_status: 500, error_code: null, error_action: null, last_error: null,
      created_at: '2026-12-03T08:35:00Z', sent_at: null, retry_of_request_id: retryOf });
    const A = 'a1000000-0000-4000-8000-000000000001';
    const B = 'a1000000-0000-4000-8000-000000000002';
    const C = 'a1000000-0000-4000-8000-000000000003';
    const D = 'a1000000-0000-4000-8000-000000000004';
    operatorServer({
      'GET /api/v1/admin/abdm/status': () => json(200, { enabled: true, environment: 'sandbox', hosts: {}, clock_skew: false,
        host_db_clock_gap_seconds: 0, callback_token_verify: true, waiting_publications: 0, dropped_last_24h: {},
        requests: { QUEUED: 0, SENDING: 0, ACCEPTED: 0, ANSWERED: 0, DONE: 0, FAILED: 0,
        DROPPED_BY_GATE: 0, NO_ANSWER: 0, EXPIRED_THROTTLED: 0 } } satisfies AbdmStatus),
      'GET /api/v1/admin/abdm/requests': () => json(200, { items: [row(A, 'ON_DISCOVER', 'FAILED'),
        row(B, 'ABHA_LOGIN_OTP', 'FAILED'), row(C, 'LINK_CARE_CONTEXT', 'FAILED'), row(D, 'LINK_CARE_CONTEXT', 'FAILED', C)],
      total: 4 } satisfies AbdmRequests),
      'GET /api/v1/admin/abdm/callbacks': () => json(200, { items: [], total: 0 } satisfies AbdmCallbacks),
      'GET /api/v1/admin/abdm/labs': () => json(200, { items: [], total: 0 } satisfies AbdmLabs),
      'GET /api/v1/admin/abdm/linked-then-withdrawn': () => json(200, { items: [], total: 0 } satisfies AbdmLinkedThenWithdrawn),
      'GET /api/v1/admin/abdm/declined-after-link': () => json(200, { items: [], total: 0 } satisfies AbdmDeclinedAfterLink),
    });
    renderAt('/operator/abdm');
    const table = (await screen.findByRole('heading', { name: /Requests that need a look/ })).closest('section')!;
    await within(table).findByText('ON_DISCOVER');
    const buttons = within(table).getAllByRole('button', { name: /Send .* again/ });
    // Only D (C was already re-sent as D; ON_DISCOVER and OTP calls are never re-sent).
    expect(buttons).toHaveLength(1);
    expect(table).toHaveTextContent(/never re-sent/i);
    expect(table).toHaveTextContent(/already re-sent/i);
  });
});
