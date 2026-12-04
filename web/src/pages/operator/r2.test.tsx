/**
 * Web review round 2 — operator pages (Z-4, Z-13 (c), Z-14 / SEC2-4, Z-15 / API2-23..API2-29, Z-16 / API2-30).
 * Every re-read after an act answers after a REAL delay (DONT-DO #132): an instant fake would hide a lost message.
 */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, describe, expect, test, vi } from 'vitest';
import type { AbdmCallbacks, AbdmDeclinedAfterLink, AbdmLabs, AbdmLinkedThenWithdrawn, AbdmRequestRow, AbdmRequests,
  AbdmRequestStatus, AbdmRetried, AbdmStatus, OperatorCriticalAlerts, WrongAbhaMarked, AbdmLabProfileSaved, AbdmBridgeUrlQueued } from '../../api/admin-types';
import { CLINIC_ID, LAB_ID, LAB_SUMMARY, memberRow, memberView, operatorServer } from '../../test/operator';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';
import type { Op } from '../../text/operator';

afterEach(() => { vi.unstubAllGlobals(); });
beforeAll(async () => { await import('../../areas/operator/OperatorArea'); }, 120_000);

type U = ReturnType<typeof userEvent.setup>;
const dlg = () => screen.getByRole('dialog');
const later = <T,>(ms: number, answer: () => T) => new Promise<T>((ok) => { setTimeout(() => ok(answer()), ms); });
const lost = () => Promise.reject(new TypeError('network'));

const APP_ID = 'a0000000-0000-4000-8000-0000000000a9';
const ISSUED: Op['InviteIssued'] = { invite_id: 'i1', member_id: LAB_ID, destination_mask: '98xxxxxx77', expires_at: '2026-12-05T08:35:00Z' };
const DOCTOR: Op['DoctorOut'] = { id: 'd0000000-0000-4000-8000-0000000000d1', full_name: 'Dr Meera Iyer', council: 'SMC-KA',
  registration_number: 'KA-123', hpr_id: null, verification_status: 'PENDING' as const, is_active: true, has_login: false,
  created_at: '2026-12-01T05:00:00Z' };
const DOCTOR_2: Op['DoctorOut'] = { ...DOCTOR, id: 'd0000000-0000-4000-8000-0000000000d2', full_name: 'Dr Ravi Rao', registration_number: 'KA-456' };
const MEMBER_EV: Op['EvidenceOut'] = { id: 'e0000000-0000-4000-8000-000000000001', kind: 'CE_REGISTRATION' as const, document_name: 'ce.pdf',
  content_type: 'application/pdf', size_bytes: 100, sha256: null, created_at: '2026-12-01T05:00:00Z', doctor_id: null,
  added_by_actor_type: 'DASHBOARD_USER', source: 'MEMBER' as const };
const DOCTOR_EV: Op['EvidenceOut'] = { ...MEMBER_EV, id: 'e0000000-0000-4000-8000-000000000002', kind: 'MEDICAL_COUNCIL_REGISTRATION' as const,
  document_name: 'council.pdf', doctor_id: DOCTOR.id };
const DOCTOR_2_EV: Op['EvidenceOut'] = { ...DOCTOR_EV, id: 'e0000000-0000-4000-8000-000000000003', document_name: 'ravi-council.pdf',
  doctor_id: DOCTOR_2.id };
const NABL_EV: Op['EvidenceOut'] = { ...MEMBER_EV, id: 'e0000000-0000-4000-8000-000000000004', kind: 'NABL_CERTIFICATE' as const,
  document_name: 'nabl.pdf' };

function clinicView(over: Partial<Op['AdminMemberView']> = {}) {
  return memberView({ doctors: [DOCTOR], evidence: [MEMBER_EV, DOCTOR_EV], ...over }, { id: CLINIC_ID, kind: 'CLINIC',
    legal_name: 'Sunrise Clinic', verification_status: 'PENDING' });
}

function lab(extra: Record<string, Handler> = {}, p: Partial<Op['MemberProfileOut']> = {}) {
  return operatorServer({ [`GET /api/v1/admin/members/${LAB_ID}`]: () => later(60, () => json(200, memberView({}, p))), ...extra });
}

async function box(name: string | RegExp) {
  return (await screen.findByRole('heading', { name })).closest('section')!;
}

// ------------------------------------------------------------------------------------------------ SEC2-4 / Z-14

describe('operator acts ask first and name their target (SEC2-4, Z-14)', () => {
  test('operator_authorisation_names_the_app_and_clinic_before_sending', async () => {
    const user = userEvent.setup();
    const server = operatorServer({
      [`GET /api/v1/admin/members/${CLINIC_ID}`]: () => json(200, clinicView()),
      [`GET /api/v1/admin/members/${APP_ID}`]: () => later(60, () => json(200, memberView({}, { id: APP_ID, kind: 'APP',
        legal_name: 'Family Health App', app_kind: 'PHR' }))),
      'POST /api/v1/admin/app-authorisations': () => json(201, { id: 'a1', clinic_member_id: CLINIC_ID, app_member_id: APP_ID,
        granted_at: '2026-12-03T08:35:00Z', revoked_at: null } satisfies Op['AuthorisationOut']),
    });
    renderAt(`/operator/members/${CLINIC_ID}`);
    await user.type(await screen.findByLabelText(/^App member id/), APP_ID);
    await user.click(screen.getByRole('button', { name: 'Record the authorisation' }));
    const dialog = await screen.findByRole('dialog', { name: 'Record this authorisation?' });
    expect(await within(dialog).findByText(/Family Health App/)).toBeInTheDocument();
    expect(dialog).toHaveTextContent('Software (app) — PHR');
    expect(dialog).toHaveTextContent('Sunrise Clinic');
    expect(server.called('POST /api/v1/admin/app-authorisations')).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Yes, record it' }));
    expect(await screen.findByText('Recorded on 3 Dec 2026, 14:05 IST.')).toBeInTheDocument();
    expect(server.called('POST /api/v1/admin/app-authorisations')[0]!.body).toEqual({ clinic_member_id: CLINIC_ID, app_member_id: APP_ID });
  });

  test('authorisation_of_a_member_that_is_not_an_app_is_refused_in_the_dialog', async () => {
    const user = userEvent.setup();
    const server = operatorServer({
      [`GET /api/v1/admin/members/${CLINIC_ID}`]: () => json(200, clinicView()),
      [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, { legal_name: 'Hill Diagnostics' })),
    });
    renderAt(`/operator/members/${CLINIC_ID}`);
    await user.type(await screen.findByLabelText(/^App member id/), LAB_ID);
    await user.click(screen.getByRole('button', { name: 'Record the authorisation' }));
    const dialog = await screen.findByRole('dialog', { name: 'Record this authorisation?' });
    expect(await within(dialog).findByText(/is a Lab, not an app/)).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Yes, record it' })).toBeDisabled();
    expect(server.called('POST /api/v1/admin/app-authorisations')).toHaveLength(0);
  });

  test('contact_change_reads_the_destination_back_and_confirms', async () => {
    const user = userEvent.setup();
    const url = `POST /api/v1/admin/members/${LAB_ID}/contact-change`;
    const server = lab({ [url]: () => json(201, ISSUED) });
    renderAt(`/operator/members/${LAB_ID}`);
    const b = await box("Change the member's contact");
    await user.type(within(b).getByLabelText(/^Mobile number or email address/), '9876500002');
    await user.type(within(b).getByLabelText(/^Type it again/), '9876500003');
    await user.click(within(b).getByRole('button', { name: 'Send the change link' }));
    expect(await within(b).findByText('The two entries differ. Type the new contact again.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    await user.clear(within(b).getByLabelText(/^Type it again/));
    await user.type(within(b).getByLabelText(/^Type it again/), '9876500002');
    await user.click(within(b).getByRole('button', { name: 'Send the change link' }));
    expect(dlg()).toHaveTextContent('+91 98765 00002');
    expect(dlg()).toHaveTextContent('Hill Diagnostics');
    expect(server.called(url)).toHaveLength(0);
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    expect(await within(b).findByText(/A link was sent to 98xxxxxx77/)).toBeInTheDocument();
    expect(server.called(url)[0]!.body).toEqual({ channel: 'SMS', destination: '9876500002' });
  });

  test('key_claim_asks_first_naming_the_member', async () => {
    const user = userEvent.setup();
    const url = `POST /api/v1/admin/members/${LAB_ID}/api-key-claims`;
    const server = lab({ [url]: () => json(201, { claim_id: 'k1', member_id: LAB_ID, destination_mask: '98xxxxxx77',
      expires_at: '2026-12-05T08:35:00Z' } satisfies Op['KeyClaimIssued']) });
    renderAt(`/operator/members/${LAB_ID}`);
    const b = await box('An API key for the member');
    await user.type(within(b).getByLabelText(/^What the key is for/), 'Lab software');
    await user.click(within(b).getByRole('button', { name: 'Send a key-claim link' }));
    expect(dlg()).toHaveTextContent('Hill Diagnostics');
    expect(dlg()).toHaveTextContent('Lab software');
    expect(server.called(url)).toHaveLength(0);
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    await waitFor(() => expect(server.called(url)).toHaveLength(1));
  });

  test('reissue_asks_first_naming_the_member', async () => {
    const user = userEvent.setup();
    const url = `POST /api/v1/admin/members/${LAB_ID}/reissue-invite`;
    const server = lab({ [url]: () => json(200, ISSUED) }, { channel_confirmed: false, verification_status: 'PENDING' });
    renderAt(`/operator/members/${LAB_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Send the invitation link again' }));
    const dialog = screen.getByRole('dialog', { name: 'Send the invitation link again?' });
    expect(dialog).toHaveTextContent('Hill Diagnostics');
    expect(dialog).toHaveTextContent(/old link stops working/);
    expect(server.called(url)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Yes, do it' }));
    expect(await screen.findByText(/A new link was sent to 98xxxxxx77/)).toBeInTheDocument();
  });

  function abdm(extra: Record<string, Handler> = {}) {
    return operatorServer({
      'GET /api/v1/admin/abdm/status': () => json(200, { enabled: true, environment: 'sandbox', hosts: {}, clock_skew: false,
        host_db_clock_gap_seconds: 0, callback_token_verify: true, waiting_publications: 0, dropped_last_24h: {},
        requests: { QUEUED: 0, SENDING: 0, ACCEPTED: 0, ANSWERED: 0, DONE: 0, FAILED: 0, DROPPED_BY_GATE: 0, NO_ANSWER: 0,
          EXPIRED_THROTTLED: 0 } } satisfies AbdmStatus),
      'GET /api/v1/admin/abdm/requests': () => json(200, { items: [], total: 0 } satisfies AbdmRequests),
      'GET /api/v1/admin/abdm/callbacks': () => json(200, { items: [], total: 0 } satisfies AbdmCallbacks),
      'GET /api/v1/admin/abdm/labs': () => later(60, () => json(200, { items: [{ member_id: LAB_ID, facility_id: 'IN2900000001',
        ready: false, missing: ['NO_HIP_NAME'], hip_name_set: false, bridge_is_hip: true, bridge_checked_at: null,
        dpa_recorded: false, hfr_id_conflict: null }], total: 1 } satisfies AbdmLabs)),
      'GET /api/v1/admin/abdm/linked-then-withdrawn': () => json(200, { items: [], total: 0 } satisfies AbdmLinkedThenWithdrawn),
      'GET /api/v1/admin/abdm/declined-after-link': () => json(200, { items: [], total: 0 } satisfies AbdmDeclinedAfterLink),
      ...extra,
    });
  }

  test('lab_profile_asks_first_naming_the_lab_and_the_effect', async () => {
    const user = userEvent.setup();
    const url = `PUT /api/v1/admin/abdm/labs/${LAB_ID}`;
    const server = abdm({ [url]: () => json(200, { member_id: LAB_ID, ready: false, missing: [] } satisfies AbdmLabProfileSaved) });
    renderAt('/operator/abdm');
    const row = await screen.findByTestId(`lab-${LAB_ID}`);
    await user.click(within(row).getByRole('button', { name: "Set this lab's ABDM details" }));
    await user.type(within(row).getByLabelText(/^Patient-facing name/), 'Hill Lab');
    await user.click(within(row).getByRole('button', { name: 'Save' }));
    const dialog = screen.getByRole('dialog', { name: "Save this lab's ABDM details?" });
    expect(dialog).toHaveTextContent(LAB_ID);
    expect(dialog).toHaveTextContent('IN2900000001');
    expect(dialog).toHaveTextContent('Hill Lab');
    expect(dialog).toHaveTextContent(/ABHA app/);
    expect(server.called(url)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Yes, save' }));
    await waitFor(() => expect(server.called(url)).toHaveLength(1));
    expect(await within(row).findByText('Saved.')).toBeInTheDocument();
  });

  test('bridge_url_asks_first', async () => {
    const user = userEvent.setup();
    const server = abdm({ 'POST /api/v1/admin/abdm/bridge/url': () => json(202, { request_id: 'q1' } satisfies AbdmBridgeUrlQueued) });
    renderAt('/operator/abdm');
    await user.click(await screen.findByRole('button', { name: 'Send our callback address to ABDM' }));
    const dialog = screen.getByRole('dialog', { name: 'Send our callback address to ABDM?' });
    expect(dialog).toHaveTextContent(/every lab/i);
    expect(server.called('POST /api/v1/admin/abdm/bridge/url')).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Yes, send it' }));
    expect(await screen.findByText('Queued: the address will be sent to ABDM.')).toBeInTheDocument();
  });
});

// ------------------------------------------------------------------------------------------------ Z-13 (c)

describe('text status: self links (Z-13 c)', () => {
  test('texts_page_shows_self_links_per_sender_and_india_day', async () => {
    const SENDER = 'e1100000-0000-4000-8000-0000000000e1';
    operatorServer({
      'GET /api/v1/admin/texts/phone-status': () => json(200, { unreadable: 0, key_not_available: 0, rows: [],
        self_links: [{ sender_member_id: SENDER, clinic_member_id: SENDER, india_day: '2026-12-03', self_links: 4, found: 4 },
          { sender_member_id: SENDER, clinic_member_id: SENDER, india_day: '2026-12-02', self_links: 1, found: 0 }],
        self_link_labs: [], self_link_phones: [] } satisfies Op['PhoneTextStatus']),
      'GET /api/v1/admin/texts/cancelled-orders': () => json(200, { days: 7, rows: [] } satisfies Op['CancelledOrderStatus']),
    });
    renderAt('/operator/texts');
    const table = await screen.findByRole('table', { name: /Links patients asked for/ });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('3 Dec 2026');
    expect(rows[0]).toHaveTextContent('4');
    expect(within(rows[0]!).getAllByRole('link', { name: SENDER })[0]).toHaveAttribute('href', `/operator/members/${SENDER}`);
  });

  test('texts_page_says_when_no_self_link_was_asked_for', async () => {
    operatorServer({
      'GET /api/v1/admin/texts/phone-status': () => json(200, { unreadable: 0, key_not_available: 0, rows: [],
        self_links: [], self_link_labs: [], self_link_phones: [] } satisfies Op['PhoneTextStatus']),
      'GET /api/v1/admin/texts/cancelled-orders': () => json(200, { days: 7, rows: [] } satisfies Op['CancelledOrderStatus']),
    });
    renderAt('/operator/texts');
    expect(await screen.findByText(/No patient asked for a new link/)).toBeInTheDocument();
  });
});

// ------------------------------------------------------------------------------------------------ Z-4

describe('Enter never sends (Z-4)', () => {
  test('enter_in_an_invite_field_sends_nothing', async () => {
    const user = userEvent.setup();
    const server = operatorServer({
      'GET /api/v1/admin/members': () => json(200, { items: [], next_after: null } satisfies Op['MemberPage']),
      'POST /api/v1/admin/invites': () => json(201, ISSUED),
    });
    renderAt('/operator/members');
    const b = await box('Invite a new member');
    await user.type(within(b).getByLabelText(/^Legal name/), 'Lotus Clinic');
    await user.type(within(b).getByLabelText(/^Mobile number or email address/), '9876500001{Enter}');
    expect(server.called('POST /api/v1/admin/invites')).toHaveLength(0);
  });

  test('enter_in_the_plan_reason_sends_nothing', async () => {
    const user = userEvent.setup();
    const url = `POST /api/v1/admin/billing/labs/${LAB_ID}/plan`;
    const server = billingServer({ [url]: () => json(201, PLAN_OUT) });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const b = await box('Assign a plan');
    await user.selectOptions(within(b).getByLabelText(/^Plan/), 'STANDARD');
    fireEvent.change(within(b).getByLabelText(/^From the month/), { target: { value: '2027-01' } });
    await user.type(within(b).getByLabelText(/^Reason for the record/), 'Agreed by phone{Enter}');
    expect(server.called(url)).toHaveLength(0);
  });
});

// ------------------------------------------------------------------------------------------------ billing fixtures

const ST_ID = '57a7e000-0000-4000-8000-000000000001';
const SUMMARY: Op['StatementSummaryOut'] = { statement_id: ST_ID, lab_id: LAB_ID, billing_month: '2026-11', document_kind: 'TAX_INVOICE',
  invoice_no: 'ONN/26-27/0007', issued_on: '2026-12-01', due_on: '2026-12-16', total_paise: 117882 };
const STATEMENT: Op['StatementOut'] = { ...SUMMARY, billing_plan: 'STANDARD', price_list_version: 2, trial: false, reverse_charge: false,
  sac_code: '998319', place_of_supply_state: 'KA', place_of_supply_code: '29',
  supplier: { name: 'Order Network – TEST ONLY', address: '1 Test Road', gstin: '29AAACN1234Q1Z6', state: 'KA' },
  recipient: { name: 'Hill Diagnostics', address: '5 Hill Road', gstin: null, state: 'KA' },
  lines: [{ item: 'PLAN_MONTHLY', description: 'Standard plan', quantity: 1, unit_paise: 99900, amount_paise: 99900 }],
  taxable_paise: 99900, cgst_rate_bp: 900, cgst_paise: 8991, sgst_rate_bp: 900, sgst_paise: 8991, igst_rate_bp: 0,
  igst_paise: 0, credit_notes: [] };
const PLAN_OUT: Op['PlanAssignmentOut'] = { assignment_id: 'p1', lab_id: LAB_ID, billing_plan: 'STANDARD', effective_from: '2027-01',
  trial_until: null, assigned_at: '2026-12-03T08:35:00Z' };
const PAYMENT: Op['PaymentOut'] = { payment_id: 'aa000000-0000-4000-8000-0000000000a1', lab_id: LAB_ID, amount_paise: 11788200,
  method: 'UPI', payment_kind: 'PAYMENT', received_on: '2026-12-02', reference: 'UPI-REF-77', reversal_reason: null,
  reverses_payment_id: null, tds_financial_year: null, tds_quarter: null };
const CREDIT: Op['CreditNoteOut'] = { credit_note_id: 'cn2', credit_note_no: 'ONN/CN/26-27/0002', credit_note_kind: 'WAIVER',
  against_statement_id: ST_ID, issued_on: '2026-12-03', taxable_paise: 12712, cgst_paise: 1144, sgst_paise: 1144, igst_paise: 0,
  round_off_paise: 0, total_paise: 15000 };

function billingServer(extra: Record<string, Handler> = {}) {
  return operatorServer({
    'GET /api/v1/admin/billing/statements': () => json(200, { items: [SUMMARY] } satisfies Op['StatementsOut']),
    [`GET /api/v1/admin/billing/statements/${ST_ID}`]: () => later(60, () => json(200, STATEMENT)),
    'GET /api/v1/admin/billing/dues': () => json(200, { items: [] } satisfies Op['DuesOut']),
    [`GET /api/v1/admin/billing/labs/${LAB_ID}/summary`]: () => later(60, () => json(200, LAB_SUMMARY)),
    [`GET /api/v1/admin/billing/labs/${LAB_ID}/tds-awaited`]: () => later(60, () => json(200, { items: [] } satisfies Op['TdsAwaitedListOut'])),
    ...extra,
  });
}

const SUMMARY_GET = `GET /api/v1/admin/billing/labs/${LAB_ID}/summary`;

// ------------------------------------------------------------------------------------------------ Z-16 / API2-30

describe('surviving mutants (Z-16, API2-30)', () => {
  test('summary_rereads_after_a_waiver', async () => {
    // M9: the lab's summary is read again after a waiver credit note (the plan path was the only one tested).
    const user = userEvent.setup();
    const server = billingServer({ [`POST /api/v1/admin/billing/statements/${ST_ID}/waive`]: () => json(201, CREDIT) });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    await screen.findByTestId('lab-summary');
    const before = server.called(SUMMARY_GET).length;
    await user.click(await screen.findByRole('button', { name: 'Open ONN/26-27/0007' }));
    const article = await screen.findByRole('article');
    await user.type(within(article).getByLabelText(/^Amount in rupees/), '150');
    await user.selectOptions(within(article).getByLabelText(/^Reason/), 'GOODWILL');
    await user.click(within(article).getByRole('button', { name: 'Issue the waiver credit note' }));
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, issue it' }));
    await waitFor(() => expect(server.called(SUMMARY_GET).length).toBe(before + 1));
  });

  test('summary_rereads_after_a_payment', async () => {
    // M10
    const user = userEvent.setup();
    const server = billingServer({ [`POST /api/v1/admin/billing/labs/${LAB_ID}/payments`]: () => json(201, PAYMENT) });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    await screen.findByTestId('lab-summary');
    const before = server.called(SUMMARY_GET).length;
    const b = await box('Record money received');
    await user.type(within(b).getByLabelText(/^Amount in rupees/), '117882');
    await user.selectOptions(within(b).getByLabelText(/^How it was paid/), 'UPI');
    await user.type(within(b).getByLabelText(/^Reference/), 'UPI-REF-77');
    await user.type(within(b).getByLabelText(/^Received on/), '2026-12-02');
    await user.click(within(b).getByRole('button', { name: 'Record the payment' }));
    await user.click(within(dlg()).getByRole('button', { name: /^Yes/ }));
    await waitFor(() => expect(server.called(SUMMARY_GET).length).toBe(before + 1));
  });

  test('doctor_approve_lists_only_that_doctors_evidence_not_another_doctors', async () => {
    // M1: a SECOND doctor's evidence is never offered for the first doctor's approval.
    const user = userEvent.setup();
    operatorServer({ [`GET /api/v1/admin/members/${CLINIC_ID}`]: () => json(200, clinicView({ doctors: [DOCTOR, DOCTOR_2],
      evidence: [MEMBER_EV, DOCTOR_EV, DOCTOR_2_EV] })) });
    renderAt(`/operator/members/${CLINIC_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Approve Dr Meera Iyer' }));
    const dialog = dlg();
    expect(within(dialog).getByLabelText(/council\.pdf/)).toBeInTheDocument();
    expect(within(dialog).queryByLabelText(/ravi-council\.pdf/)).toBeNull();
    expect(within(dialog).queryByLabelText(/ce\.pdf/)).toBeNull();
  });

  test('nabl_check_sends_only_nabl_certificate_ids', async () => {
    // M22: a ticked CE registration never travels as NABL evidence.
    const user = userEvent.setup();
    const url = `POST /api/v1/admin/members/${LAB_ID}/nabl-verification`;
    const server = operatorServer({
      [`GET /api/v1/admin/members/${LAB_ID}`]: () => later(60, () => json(200, memberView({ evidence: [MEMBER_EV, NABL_EV] },
        { nabl_number: 'MC-1234', nabl_verified: false }))),
      [url]: () => json(200, memberRow(LAB_ID, 'Hill Diagnostics')),
    });
    renderAt(`/operator/members/${LAB_ID}`);
    await user.click(await screen.findByLabelText(/ce\.pdf/));
    await user.click(screen.getByLabelText(/nabl\.pdf/));
    await user.click(screen.getByRole('button', { name: 'Record that the NABL certificate was checked' }));
    await user.click(within(dlg()).getByRole('button', { name: /^Yes/ }));
    await waitFor(() => expect(server.called(url)).toHaveLength(1));
    expect(server.called(url)[0]!.body).toEqual({ evidence_ids: [NABL_EV.id], profile_version: 7 });
  });

  test('support_view_closed_no_doctor_alert_is_not_an_open_alert', async () => {
    // M15: an alert the operator closed (NO_DOCTOR, not acknowledged) is never drawn as an open critical alert.
    const ORDER = '0d0d0d0d-0000-4000-8000-0000000000c4';
    operatorServer({ [`GET /api/v1/admin/orders/${ORDER}`]: () => json(200, {
      id: ORDER, short_ref: '0D0D0D0D', order_kind: 'LAB', status: 'REPORT_READY', status_changed_at: '2026-12-03T09:05:00Z',
      created_at: '2026-12-03T08:35:00Z', door: 'API', sender_member_id: CLINIC_ID, clinic_member_id: null, lab_member_id: LAB_ID,
      attention: null,
      critical_alert: { id: 'a1a1a1a1-0000-4000-8000-000000000001', report_id: 'b2b2b2b2-0000-4000-8000-000000000002',
        raised_at: '2026-12-03T09:00:00Z', escalate_due_at: '2026-12-03T09:30:00Z', escalated_at: null, acknowledged_at: null,
        acknowledged_role: null, escalated_to: 0, escalation_reached_nobody: true, closed_reason: 'PATIENT_CONFIRMED_CARE',
        no_doctor: true },
      sends: [], events: [] } satisfies Op['SupportOrder']) });
    renderAt(`/operator/orders/${ORDER}`);
    expect(await screen.findByText(/Closed: PATIENT_CONFIRMED_CARE/)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByText(/reached NOBODY/)).toBeNull();
  });
});

// ------------------------------------------------------------------------------------------------ Z-15

describe('lost answers and re-reads (Z-15)', () => {
  test('doctor_decision_profile_changed_rereads', async () => {
    // API2-23
    const user = userEvent.setup();
    let reads = 0;
    const server = operatorServer({
      [`GET /api/v1/admin/members/${CLINIC_ID}`]: () => { reads += 1; return later(60, () => json(200, clinicView())); },
      [`POST /api/v1/admin/members/${CLINIC_ID}/doctors/${DOCTOR.id}/verification`]: () =>
        refusal(409, 'PROFILE_CHANGED', 'The profile changed'),
    });
    renderAt(`/operator/members/${CLINIC_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Approve Dr Meera Iyer' }));
    await user.click(within(dlg()).getByLabelText(/council\.pdf/));
    await user.type(within(dlg()).getByLabelText(/^Note for the record/), 'Council register checked');
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    await waitFor(() => expect(reads).toBe(2));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(await screen.findByText(/changed since you looked/)).toBeInTheDocument();
    // Still on screen after the re-read answered.
    await new Promise((ok) => { setTimeout(ok, 120); });
    expect(screen.getByText(/changed since you looked/)).toBeInTheDocument();
    expect(server.called(`POST /api/v1/admin/members/${CLINIC_ID}/doctors/${DOCTOR.id}/verification`)).toHaveLength(1);
  });

  test('other_evidence_keeps_the_chosen_doctor', async () => {
    // API2-24
    const user = userEvent.setup();
    const url = `POST /api/v1/admin/members/${CLINIC_ID}/evidence`;
    const server = operatorServer({
      [`GET /api/v1/admin/members/${CLINIC_ID}`]: () => later(60, () => json(200, clinicView())),
      [url]: () => json(201, { ...MEMBER_EV, id: 'e9', kind: 'OTHER', document_name: 'letter.pdf', doctor_id: DOCTOR.id } satisfies Op['EvidenceOut']),
    });
    renderAt(`/operator/members/${CLINIC_ID}`);
    const b = await box('Record evidence the network gathered');
    await user.selectOptions(within(b).getByLabelText(/^Kind of evidence/), 'OTHER');
    await user.selectOptions(within(b).getByLabelText(/^Which doctor it is about/), DOCTOR.id);
    await user.upload(within(b).getByLabelText(/^The file you kept/), new File(['x'], 'letter.pdf', { type: 'application/pdf' }));
    await user.click(within(b).getByRole('button', { name: 'Record the evidence' }));
    await waitFor(() => expect(server.called(url)).toHaveLength(1));
    expect(server.called(url)[0]!.body).toMatchObject({ kind: 'OTHER', doctor_id: DOCTOR.id });
  });

  test('patient_contacted_409_rereads_the_list_and_says_it_was_closed', async () => {
    // API2-25
    const user = userEvent.setup();
    const ORDER = '0d0d0d0d-0000-4000-8000-0000000000c4';
    let reads = 0;
    operatorServer({
      'GET /api/v1/admin/critical-alerts': () => { reads += 1; return later(60, () => json(200, { items: reads === 1
        ? [{ order_id: ORDER, kind: 'NO_DOCTOR', reason: 'UNREACHED', since: '2026-12-03T09:00:00Z' }] : [] } satisfies OperatorCriticalAlerts)); },
      [`POST /api/v1/admin/critical-alerts/${ORDER}/patient-contacted`]: () => refusal(409, 'ALREADY_ACKNOWLEDGED', 'Already acknowledged'),
    });
    renderAt('/operator/critical-alerts');
    await user.click(await screen.findByRole('button', { name: 'Patient contacted' }));
    await user.click(within(dlg()).getByLabelText(/confirmed with the lab/));
    await user.click(within(dlg()).getByRole('button', { name: 'Record it' }));
    await waitFor(() => expect(reads).toBe(2));
    expect(await screen.findByText(/already closed by someone else/)).toBeInTheDocument();
    expect(await screen.findByText('No critical result is waiting for the network team.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  test('send_again_hidden_once_resent_even_while_the_replacement_is_queued', async () => {
    // API2-26: the replacement starts QUEUED (in no list): the original row must not offer "Send again" a second time.
    const user = userEvent.setup();
    const A = 'a1000000-0000-4000-8000-000000000001';
    const row = (id: string, st: AbdmRequestStatus, retryOf: string | null = null): AbdmRequestRow => ({ id, op: 'LINK_CARE_CONTEXT',
      status: st, facility_id: null, order_id: null, attempts: 1, http_status: 500, error_code: null, error_action: null,
      last_error: null, created_at: '2026-12-03T08:35:00Z', sent_at: null, retry_of_request_id: retryOf });
    operatorServer({
      'GET /api/v1/admin/abdm/status': () => json(200, { enabled: true, environment: 'sandbox', hosts: {}, clock_skew: false,
        host_db_clock_gap_seconds: 0, callback_token_verify: true, waiting_publications: 0, dropped_last_24h: {},
        requests: { QUEUED: 1, SENDING: 0, ACCEPTED: 0, ANSWERED: 0, DONE: 0, FAILED: 1, DROPPED_BY_GATE: 0, NO_ANSWER: 0,
          EXPIRED_THROTTLED: 0 } } satisfies AbdmStatus),
      'GET /api/v1/admin/abdm/requests': (c) => later(60, () => json(200, (new URL(c.url, 'http://x').searchParams.get('status') === 'FAILED'
        ? { items: [row(A, 'FAILED')], total: 1 } : { items: [], total: 0 }) satisfies AbdmRequests)),
      [`POST /api/v1/admin/abdm/requests/${A}/retry`]: () => json(201, { request_id: 'q-new', retry_of_request_id: A } satisfies AbdmRetried),
      'GET /api/v1/admin/abdm/callbacks': () => json(200, { items: [], total: 0 } satisfies AbdmCallbacks),
      'GET /api/v1/admin/abdm/labs': () => json(200, { items: [], total: 0 } satisfies AbdmLabs),
      'GET /api/v1/admin/abdm/linked-then-withdrawn': () => json(200, { items: [], total: 0 } satisfies AbdmLinkedThenWithdrawn),
      'GET /api/v1/admin/abdm/declined-after-link': () => json(200, { items: [], total: 0 } satisfies AbdmDeclinedAfterLink),
    });
    renderAt('/operator/abdm');
    const section = await box(/Requests that need a look/);
    await user.click(await within(section).findByRole('button', { name: 'Send LINK_CARE_CONTEXT again' }));
    expect(await within(section).findByText('Sent again as a new request.')).toBeInTheDocument();
    await new Promise((ok) => { setTimeout(ok, 150); });
    expect(within(section).queryByRole('button', { name: 'Send LINK_CARE_CONTEXT again' })).toBeNull();
    expect(section).toHaveTextContent(/Already re-sent/);
  });

  test('send_again_hidden_when_the_replacement_is_in_another_status_list', async () => {
    // API2-26: the original FAILED, its replacement NO_ANSWER — looked up across the lists.
    const A = 'a1000000-0000-4000-8000-000000000001';
    const B = 'a1000000-0000-4000-8000-000000000002';
    const row = (id: string, st: AbdmRequestStatus, retryOf: string | null = null): AbdmRequestRow => ({ id, op: 'LINK_CARE_CONTEXT',
      status: st, facility_id: null, order_id: null, attempts: 1, http_status: 500, error_code: null, error_action: null,
      last_error: null, created_at: '2026-12-03T08:35:00Z', sent_at: null, retry_of_request_id: retryOf });
    operatorServer({
      'GET /api/v1/admin/abdm/status': () => json(200, { enabled: true, environment: 'sandbox', hosts: {}, clock_skew: false,
        host_db_clock_gap_seconds: 0, callback_token_verify: true, waiting_publications: 0, dropped_last_24h: {},
        requests: { QUEUED: 0, SENDING: 0, ACCEPTED: 0, ANSWERED: 0, DONE: 0, FAILED: 1, DROPPED_BY_GATE: 0, NO_ANSWER: 1,
          EXPIRED_THROTTLED: 0 } } satisfies AbdmStatus),
      'GET /api/v1/admin/abdm/requests': (c) => {
        const st = new URL(c.url, 'http://x').searchParams.get('status');
        return json(200, (st === 'FAILED' ? { items: [row(A, 'FAILED')], total: 1 }
          : st === 'NO_ANSWER' ? { items: [row(B, 'NO_ANSWER', A)], total: 1 } : { items: [], total: 0 }) satisfies AbdmRequests);
      },
      'GET /api/v1/admin/abdm/callbacks': () => json(200, { items: [], total: 0 } satisfies AbdmCallbacks),
      'GET /api/v1/admin/abdm/labs': () => json(200, { items: [], total: 0 } satisfies AbdmLabs),
      'GET /api/v1/admin/abdm/linked-then-withdrawn': () => json(200, { items: [], total: 0 } satisfies AbdmLinkedThenWithdrawn),
      'GET /api/v1/admin/abdm/declined-after-link': () => json(200, { items: [], total: 0 } satisfies AbdmDeclinedAfterLink),
    });
    renderAt('/operator/abdm');
    const section = await box(/Requests that need a look/);
    expect(await within(section).findByText(/Already re-sent/)).toBeInTheDocument();
    expect(within(section).queryByRole('button', { name: 'Send LINK_CARE_CONTEXT again' })).toBeNull();
  });

  test('suspend_lost_answer_says_could_not_confirm_and_rereads', async () => {
    // API2-27
    const user = userEvent.setup();
    let reads = 0;
    operatorServer({
      [`GET /api/v1/admin/members/${LAB_ID}`]: () => { reads += 1; return later(60, () => json(200, memberView({},
        reads === 1 ? {} : { suspended: true, suspension_reason: 'COMPLAINT' }))); },
      [`POST /api/v1/admin/members/${LAB_ID}/suspend`]: lost,
    });
    renderAt(`/operator/members/${LAB_ID}`);
    await user.selectOptions(await screen.findByLabelText(/^Reason/), 'COMPLAINT');
    await user.click(screen.getByRole('button', { name: 'Suspend this member' }));
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    expect(await screen.findByText(/We could not confirm whether the suspension was recorded/)).toBeInTheDocument();
    await waitFor(() => expect(reads).toBe(2));
    expect(await screen.findByText(/Suspended/)).toBeInTheDocument();
    expect(screen.getByText(/We could not confirm whether the suspension was recorded/)).toBeInTheDocument();
  });

  test('wrong_abha_lost_answer_says_could_not_confirm', async () => {
    // API2-27: a retry that answers 409 NOTHING_BOUND then is not "the mark failed".
    const user = userEvent.setup();
    const ORDER = '0d0d0d0d-0000-4000-8000-0000000000c4';
    const url = `POST /api/v1/admin/abdm/orders/${ORDER}/wrong-abha`;
    operatorServer({
      'GET /api/v1/admin/abdm/status': () => json(200, { enabled: true, environment: 'sandbox', hosts: {}, clock_skew: false,
        host_db_clock_gap_seconds: 0, callback_token_verify: true, waiting_publications: 0, dropped_last_24h: {},
        requests: { QUEUED: 0, SENDING: 0, ACCEPTED: 0, ANSWERED: 0, DONE: 0, FAILED: 0, DROPPED_BY_GATE: 0, NO_ANSWER: 0,
          EXPIRED_THROTTLED: 0 } } satisfies AbdmStatus),
      'GET /api/v1/admin/abdm/requests': () => json(200, { items: [], total: 0 } satisfies AbdmRequests),
      'GET /api/v1/admin/abdm/callbacks': () => json(200, { items: [], total: 0 } satisfies AbdmCallbacks),
      'GET /api/v1/admin/abdm/labs': () => json(200, { items: [], total: 0 } satisfies AbdmLabs),
      'GET /api/v1/admin/abdm/linked-then-withdrawn': () => json(200, { items: [], total: 0 } satisfies AbdmLinkedThenWithdrawn),
      'GET /api/v1/admin/abdm/declined-after-link': () => json(200, { items: [], total: 0 } satisfies AbdmDeclinedAfterLink),
      // Web review r3 (UX3-10): the mark reads the order first.
      [`GET /api/v1/admin/orders/${ORDER}`]: () => json(200, { id: ORDER, short_ref: '0D0D0D0D', order_kind: 'LAB',
        status: 'COMPLETED', status_changed_at: '2026-12-03T05:00:00Z', created_at: '2026-12-02T05:00:00Z', door: 'DASHBOARD',
        attention: null, sender_member_id: ORDER, clinic_member_id: null, lab_member_id: null, critical_alert: null, sends: [],
        events: [] } satisfies Op['SupportOrder']),
      [url]: lost,
    });
    renderAt('/operator/abdm');
    const b = await box("Mark an order's ABHA as another person's");
    await user.type(within(b).getByLabelText(/^Order id/), ORDER);
    await user.selectOptions(within(b).getByLabelText(/^Reason/), within(within(b).getByLabelText(/^Reason/)).getAllByRole('option')[1]!.getAttribute('value')!);
    await user.click(within(b).getByRole('button', { name: 'Mark the ABHA as wrong' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Mark the ABHA as wrong' }));
    expect(await within(b).findByText(/We could not confirm whether the mark was recorded/)).toBeInTheDocument();
  });

  test('reissue_and_contact_change_lost_answers_say_could_not_confirm', async () => {
    // API2-27
    const user = userEvent.setup();
    lab({
      [`POST /api/v1/admin/members/${LAB_ID}/reissue-invite`]: lost,
      [`POST /api/v1/admin/members/${LAB_ID}/contact-change`]: lost,
    }, { channel_confirmed: false, verification_status: 'PENDING' });
    renderAt(`/operator/members/${LAB_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Send the invitation link again' }));
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    expect(await screen.findByText(/We could not confirm whether a new invitation link was sent/)).toBeInTheDocument();
    const b = await box("Change the member's contact");
    await user.type(within(b).getByLabelText(/^Mobile number or email address/), '9876500002');
    await user.type(within(b).getByLabelText(/^Type it again/), '9876500002');
    await user.click(within(b).getByRole('button', { name: 'Send the change link' }));
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    expect(await within(b).findByText(/We could not confirm whether the change link was sent/)).toBeInTheDocument();
  });

  async function changedAfterLost(user: U, url: string, send: () => Promise<void>, edit: () => Promise<void>,
    server: { called(r: string): unknown[] }, warning: RegExp) {
    await send();
    await waitFor(() => expect(server.called(url)).toHaveLength(1));
    await edit();
    await send();
    expect(await screen.findByText(warning)).toBeInTheDocument();
    expect(server.called(url)).toHaveLength(1);              // never a silent second object
    await send();                                            // a second, deliberate press sends it
    await waitFor(() => expect(server.called(url)).toHaveLength(2));
    void user;
  }

  test('invite_changed_after_a_lost_answer_warns_before_a_second_invite', async () => {
    // API2-29
    const user = userEvent.setup();
    const url = 'POST /api/v1/admin/invites';
    let n = 0;
    const server = operatorServer({
      'GET /api/v1/admin/members': () => json(200, { items: [], next_after: null } satisfies Op['MemberPage']),
      [url]: () => { n += 1; return n === 1 ? lost() : json(201, ISSUED); },
    });
    renderAt('/operator/members');
    const b = await box('Invite a new member');
    await user.type(within(b).getByLabelText(/^Legal name/), 'Lotus Clinic');
    await user.type(within(b).getByLabelText(/^Mobile number or email address/), '9876500001');
    await changedAfterLost(user, url,
      () => user.click(within(b).getByRole('button', { name: 'Send the invitation' })),
      () => user.type(within(b).getByLabelText(/^Legal name/), ' Pvt'),
      server, /We could not confirm whether the invitation to Lotus Clinic was sent/);
  });

  test('plan_changed_after_a_lost_answer_warns_before_a_second_assignment', async () => {
    // API2-29
    const user = userEvent.setup();
    const url = `POST /api/v1/admin/billing/labs/${LAB_ID}/plan`;
    let n = 0;
    const server = billingServer({ [url]: () => { n += 1; return n === 1 ? lost() : json(201, PLAN_OUT); } });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const b = await box('Assign a plan');
    await user.selectOptions(within(b).getByLabelText(/^Plan/), 'STANDARD');
    fireEvent.change(within(b).getByLabelText(/^From the month/), { target: { value: '2027-01' } });
    await user.type(within(b).getByLabelText(/^Reason for the record/), 'Agreed by phone');
    await changedAfterLost(user, url,
      () => user.click(within(b).getByRole('button', { name: 'Assign the plan' })),
      () => user.type(within(b).getByLabelText(/^Reason for the record/), ' today'),
      server, /We could not confirm whether the plan .* was assigned/);
  });

  test('tds_hold_changed_after_a_lost_answer_warns_before_a_second_hold', async () => {
    // API2-29
    const user = userEvent.setup();
    const url = `POST /api/v1/admin/billing/labs/${LAB_ID}/tds-awaited`;
    let n = 0;
    const server = billingServer({ [url]: () => { n += 1; return n === 1 ? lost() : json(201, { tds_awaited_id: 't1', lab_id: LAB_ID,
      financial_year: '2026-27', quarter: 3, amount_paise: 1000000, held_until: '2027-02-15', cancelled: false,
      tds_held_paise: 1000000, certified_paise: 0 } satisfies Op['TdsAwaitedOut']); } });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    const b = await box('TDS deducted, certificate awaited');
    await user.type(within(b).getByLabelText(/^Amount in rupees/), '10000');
    await user.type(within(b).getByLabelText(/^Financial year of the TDS/), '2026-27');
    await user.selectOptions(within(b).getByLabelText(/^Quarter of the TDS/), '3');
    await changedAfterLost(user, url,
      () => user.click(within(b).getByRole('button', { name: 'Record TDS awaited' })),
      async () => { await user.clear(within(b).getByLabelText(/^Amount in rupees/)); await user.type(within(b).getByLabelText(/^Amount in rupees/), '12000'); },
      server, /We could not confirm whether the TDS hold .* was recorded/);
  });

  test('waiver_changed_after_a_lost_answer_warns_before_a_second_credit_note', async () => {
    // API2-29
    const user = userEvent.setup();
    const url = `POST /api/v1/admin/billing/statements/${ST_ID}/waive`;
    let n = 0;
    const server = billingServer({ [url]: () => { n += 1; return n === 1 ? lost() : json(201, CREDIT); } });
    renderAt(`/operator/billing/labs/${LAB_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Open ONN/26-27/0007' }));
    const article = await screen.findByRole('article');
    await user.type(within(article).getByLabelText(/^Amount in rupees/), '150');
    await user.selectOptions(within(article).getByLabelText(/^Reason/), 'GOODWILL');
    const issue = async () => {
      await user.click(within(article).getByRole('button', { name: 'Issue the waiver credit note' }));
      if (screen.queryByRole('dialog')) await user.click(within(dlg()).getByRole('button', { name: 'Yes, issue it' }));
    };
    await issue();
    await waitFor(() => expect(server.called(url)).toHaveLength(1));
    await user.click(within(dlg()).getByRole('button', { name: 'Go back' }));
    await user.clear(within(article).getByLabelText(/^Amount in rupees/));
    await user.type(within(article).getByLabelText(/^Amount in rupees/), '200');
    await user.click(within(article).getByRole('button', { name: 'Issue the waiver credit note' }));
    expect(await screen.findByText(/We could not confirm whether the waiver of ₹150.00 was issued/)).toBeInTheDocument();
    expect(server.called(url)).toHaveLength(1);
  });
});

void LAB_SUMMARY;
