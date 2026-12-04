import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { CLINIC_ID, LAB_ID, LAB_SUMMARY, memberRow, memberView, operatorServer } from '../../test/operator';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';
import type { Op } from '../../text/operator';

afterEach(() => { vi.unstubAllGlobals(); });

const APP_ID = 'a0000000-0000-4000-8000-0000000000a9';
const ISSUED: Op['InviteIssued'] = { invite_id: 'i1', member_id: LAB_ID, destination_mask: '98xxxxxx77', expires_at: '2026-12-05T08:35:00Z' };
const DOCTOR: Op['DoctorOut'] = { id: 'd0000000-0000-4000-8000-0000000000d1', full_name: 'Dr Meera Iyer', council: 'SMC-KA',
  registration_number: 'KA-123', hpr_id: null, verification_status: 'PENDING' as const, is_active: true, has_login: false,
  created_at: '2026-12-01T05:00:00Z' };

function lab(extra: Record<string, Handler> = {}, p = {}) {
  return operatorServer({ [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, p)), ...extra });
}

describe('member actions', () => {
  test('operator_invite_and_reissue', async () => {
    const user = userEvent.setup();
    const server = operatorServer({
      'GET /api/v1/admin/members': () => json(200, { items: [], next_after: null } satisfies Op['MemberPage']),
      'POST /api/v1/admin/invites': () => json(201, ISSUED),
    });
    renderAt('/operator/members');
    const box = (await screen.findByRole('heading', { name: 'Invite a new member' })).closest('section')!;
    await user.selectOptions(within(box).getByLabelText(/^Kind/), 'CLINIC');
    await user.type(within(box).getByLabelText(/^Legal name/), 'Lotus Clinic');
    await user.type(within(box).getByLabelText(/^Mobile number or email address/), '9876500001');
    await user.click(within(box).getByRole('button', { name: 'Send the invitation' }));
    expect(await screen.findByText(/Invitation sent to 98xxxxxx77/)).toBeInTheDocument();
    const call = server.called('POST /api/v1/admin/invites')[0]!;
    expect(call.body).toEqual({ kind: 'CLINIC', legal_name: 'Lotus Clinic', channel: 'SMS', destination: '9876500001' });
    expect(call.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
  });

  test('reissue_and_channel_revoke_confirms', async () => {
    const user = userEvent.setup();
    const server = lab({
      [`POST /api/v1/admin/members/${LAB_ID}/reissue-invite`]: () => json(200, ISSUED),
      [`POST /api/v1/admin/members/${LAB_ID}/channel/revoke`]: () => json(200, memberRow(LAB_ID, 'Hill')),
    }, { channel_confirmed: false, verification_status: 'PENDING' });
    renderAt(`/operator/members/${LAB_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Send the invitation link again' }));
    await user.click(within(screen.getByRole('dialog', { name: 'Send the invitation link again?' })).getByRole('button', { name: 'Yes, do it' }));
    expect(await screen.findByText(/A new link was sent to 98xxxxxx77/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Stop the invitation link' }));
    const dialog = screen.getByRole('dialog', { name: 'Stop the invitation link?' });
    expect(server.called(`POST /api/v1/admin/members/${LAB_ID}/channel/revoke`)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Yes, do it' }));
    await waitFor(() => expect(server.called(`POST /api/v1/admin/members/${LAB_ID}/channel/revoke`)).toHaveLength(1));
  });

  test('invitation_actions_hidden_once_the_link_was_used', async () => {
    lab();
    renderAt(`/operator/members/${LAB_ID}`);
    await screen.findByRole('heading', { name: 'Member actions' });
    expect(screen.queryByRole('button', { name: 'Send the invitation link again' })).toBeNull();
  });

  test('suspend_reasons_and_already_suspended_409_explained', async () => {
    const user = userEvent.setup();
    const server = lab({ [`POST /api/v1/admin/members/${LAB_ID}/suspend`]: () =>
      refusal(409, 'ALREADY_SUSPENDED', 'Already suspended for COMPLAINT') }, { suspended: true, suspension_reason: 'COMPLAINT' });
    renderAt(`/operator/members/${LAB_ID}`);
    const select = await screen.findByLabelText(/^Reason/);
    expect(within(select).getAllByRole('option').map((o) => o.textContent)).toEqual(['—', 'Registration lapsed',
      'A complaint is being looked into', 'Money owed to the network is unpaid', 'The network team is reviewing it', 'Other']);
    await user.selectOptions(select, 'NON_PAYMENT');
    await user.click(screen.getByRole('button', { name: 'Suspend this member' }));
    await user.click(within(screen.getByRole('dialog', { name: 'Suspend this member?' })).getByRole('button', { name: 'Yes, do it' }));
    expect(await screen.findByText(/never replaces it/)).toBeInTheDocument();
    expect(server.called(`POST /api/v1/admin/members/${LAB_ID}/suspend`)[0]!.body).toEqual({ reason: 'NON_PAYMENT' });
  });

  test('unsuspend_shows_the_labs_billing_stage_and_unpaid_money', async () => {
    const user = userEvent.setup();
    const server = lab({
      [`GET /api/v1/admin/billing/labs/${LAB_ID}/summary`]: () => json(200, { ...LAB_SUMMARY, billing_stage: 'PAST_GRACE',
        balance_paise: 123456789, billing_plan: 'STANDARD' } satisfies Op['BillingSummaryOut']),
      [`POST /api/v1/admin/members/${LAB_ID}/unsuspend`]: () => json(200, memberRow(LAB_ID, 'Hill')),
    }, { suspended: true, suspension_reason: 'NON_PAYMENT' });
    renderAt(`/operator/members/${LAB_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Lift the suspension' }));
    // The stage in words, never the code (web review r1, UX-24).
    expect(await screen.findByTestId('unsuspend-money')).toHaveTextContent('This lab\'s billing stage is Past the grace period; it owes ₹12,34,567.89.');
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, do it' }));
    await waitFor(() => expect(server.called(`POST /api/v1/admin/members/${LAB_ID}/unsuspend`)).toHaveLength(1));
  });

  test('contact_change_warns_the_old_contact_is_told', async () => {
    const user = userEvent.setup();
    const server = lab({ [`POST /api/v1/admin/members/${LAB_ID}/contact-change`]: () => json(201, ISSUED) });
    renderAt(`/operator/members/${LAB_ID}`);
    const box = (await screen.findByRole('heading', { name: "Change the member's contact" })).closest('section')!;
    expect(within(box).getByText(/The OLD contact is told about the change/)).toBeInTheDocument();
    await user.type(within(box).getByLabelText(/^Mobile number or email address/), '9876500002');
    await user.type(within(box).getByLabelText(/^Type it again/), '9876500002');
    await user.click(within(box).getByRole('button', { name: 'Send the change link' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, do it' }));
    expect(await within(box).findByText(/A link was sent to 98xxxxxx77/)).toBeInTheDocument();
    expect(server.called(`POST /api/v1/admin/members/${LAB_ID}/contact-change`)[0]!.body).toEqual({ channel: 'SMS', destination: '9876500002' });
  });

  test('key_claim_returns_only_its_expiry_and_destination_mask', async () => {
    const user = userEvent.setup();
    // `key` is a deliberate leak sentinel the API never sends (KeyClaimIssued has no key): the page must not show it.
    const server = lab({ [`POST /api/v1/admin/members/${LAB_ID}/api-key-claims`]: () => json(201, { claim_id: 'k1',
      member_id: LAB_ID, destination_mask: '98xxxxxx77', expires_at: '2026-12-05T08:35:00Z', key: 'onk_SHOULD_NEVER_SHOW' } satisfies Op['KeyClaimIssued'] & { key: string }) });
    renderAt(`/operator/members/${LAB_ID}`);
    const box = (await screen.findByRole('heading', { name: 'An API key for the member' })).closest('section')!;
    await user.type(within(box).getByLabelText(/^What the key is for/), 'Lab software');
    await user.click(within(box).getByRole('button', { name: 'Send a key-claim link' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, do it' }));
    expect(await within(box).findByText('A key-claim link was sent to 98xxxxxx77. It works until 5 Dec 2026, 14:05 IST.')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('onk_');
    expect(server.called(`POST /api/v1/admin/members/${LAB_ID}/api-key-claims`)[0]!.headers.get('Idempotency-Key')).toBeTruthy();
  });

  test('record_an_app_authorisation', async () => {
    const user = userEvent.setup();
    const server = operatorServer({
      [`GET /api/v1/admin/members/${CLINIC_ID}`]: () => json(200, memberView({}, { id: CLINIC_ID, kind: 'CLINIC' })),
      [`GET /api/v1/admin/members/${APP_ID}`]: () => json(200, memberView({}, { id: APP_ID, kind: 'APP', legal_name: 'Family Health App' })),
      'POST /api/v1/admin/app-authorisations': () => json(201, { id: 'a1', clinic_member_id: CLINIC_ID, app_member_id: APP_ID,
        granted_at: '2026-12-03T08:35:00Z', revoked_at: null } satisfies Op['AuthorisationOut']),
    });
    renderAt(`/operator/members/${CLINIC_ID}`);
    // A member id (UUID) — anything else is refused before sending (web review r1, API-21 / Y-13).
    await user.type(await screen.findByLabelText(/^App member id/), APP_ID);
    await user.click(screen.getByRole('button', { name: 'Record the authorisation' }));
    expect(await within(screen.getByRole('dialog')).findByText(/Family Health App/)).toBeInTheDocument();
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, record it' }));
    expect(await screen.findByText('Recorded on 3 Dec 2026, 14:05 IST.')).toBeInTheDocument();
    const call = server.called('POST /api/v1/admin/app-authorisations')[0]!;
    expect(call.body).toEqual({ clinic_member_id: CLINIC_ID, app_member_id: APP_ID });
    expect(call.headers.get('Idempotency-Key')).toBeTruthy();
  });

  test('doctor_verify_deactivate_reactivate_unlink_and_login_invite', async () => {
    const user = userEvent.setup();
    let doctor = { ...DOCTOR };
    const base = `/api/v1/admin/members/${CLINIC_ID}/doctors/${DOCTOR.id}`;
    // The doctor's own evidence: an approval rests on it (web review r1, Y-2).
    const evidence = [{ id: 'e0000000-0000-4000-8000-0000000000d9', kind: 'MEDICAL_COUNCIL_REGISTRATION' as const,
      document_name: 'council.pdf', content_type: 'application/pdf', size_bytes: 9, sha256: null,
      created_at: '2026-12-01T05:00:00Z', doctor_id: DOCTOR.id, added_by_actor_type: 'DASHBOARD_USER', source: 'MEMBER' as const }];
    const server = operatorServer({
      [`GET /api/v1/admin/members/${CLINIC_ID}`]: () => json(200, memberView({ doctors: [doctor], evidence }, { id: CLINIC_ID, kind: 'CLINIC' })),
      [`POST ${base}/verification`]: () => { doctor = { ...doctor, verification_status: 'APPROVED' as never }; return json(200, doctor); },
      [`POST ${base}/deactivate`]: () => { doctor = { ...doctor, is_active: false }; return json(200, doctor); },
      [`POST ${base}/reactivate`]: () => { doctor = { ...doctor, is_active: true }; return json(200, doctor); },
      [`POST ${base}/login-invites`]: () => { doctor = { ...doctor, has_login: true };
        return json(201, { invite_id: 'i9', role: 'DOCTOR', destination_mask: '98xxxxxx55',
          expires_at: '2026-12-05T08:35:00Z' } satisfies Op['StaffInviteIssued']); },
      [`POST ${base}/unlink`]: () => { doctor = { ...doctor, has_login: false }; return json(200, doctor); },
    });
    renderAt(`/operator/members/${CLINIC_ID}`);
    const dlg = () => screen.getByRole('dialog');
    await user.click(await screen.findByRole('button', { name: 'Approve Dr Meera Iyer' }));
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    expect(server.called(`POST ${base}/verification`)).toHaveLength(0);   // a note is needed first
    await user.type(within(dlg()).getByLabelText(/^Note for the record/), 'Council register checked');
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    expect(server.called(`POST ${base}/verification`)).toHaveLength(0);   // the doctor's evidence is needed too (Y-2)
    expect(within(dlg()).getByRole('alert')).toHaveTextContent(/at least one piece of evidence/);
    await user.click(within(dlg()).getByRole('checkbox', { name: /council\.pdf/ }));
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    await waitFor(() => expect(server.called(`POST ${base}/verification`)).toHaveLength(1));
    expect(server.called(`POST ${base}/verification`)[0]!.body).toEqual({ decision: 'APPROVE', note: 'Council register checked',
      evidence_ids: [evidence[0]!.id], profile_version: 7 });
    await user.click(await screen.findByRole('button', { name: 'Deactivate Dr Meera Iyer' }));
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    await user.click(await screen.findByRole('button', { name: 'Reactivate Dr Meera Iyer' }));
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    await user.click(await screen.findByRole('button', { name: 'Invite Dr Meera Iyer to sign in' }));
    await user.type(within(dlg()).getByLabelText(/^Doctor's mobile number/), '9876500003');
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    expect(await screen.findByText(/Invitation sent to 98xxxxxx55/)).toBeInTheDocument();
    expect(server.called(`POST ${base}/login-invites`)[0]!.body).toEqual({ full_name: 'Dr Meera Iyer', phone: '9876500003' });
    await user.click(await screen.findByRole('button', { name: "Unlink Dr Meera Iyer's login" }));
    await user.click(within(dlg()).getByRole('button', { name: 'Yes, do it' }));
    await waitFor(() => expect(server.called(`POST ${base}/unlink`)).toHaveLength(1));
    expect(server.called(`POST ${base}/deactivate`)).toHaveLength(1);
    expect(server.called(`POST ${base}/reactivate`)).toHaveLength(1);
  });

  test('member_actions_are_axe_clean', async () => {
    operatorServer({ [`GET /api/v1/admin/members/${CLINIC_ID}`]: () => json(200, memberView({ doctors: [DOCTOR] },
      { id: CLINIC_ID, kind: 'CLINIC', channel_confirmed: false })) });
    const { container } = renderAt(`/operator/members/${CLINIC_ID}`);
    await screen.findByRole('heading', { name: 'Member actions' });
    await expectNoAxeViolations(container);
  });
});

describe('catalogue', () => {
  const TEST: Op['CatalogueTestOut'] = { id: 't1', code: 'CBC', name: 'Complete blood count', components: [], is_panel: false, loinc_code: '58410-2' as string | null,
    retired: false, specimen: 'WHOLE_BLOOD', family_rule: 'ALLOWED' };

  test('catalogue_add_and_retire_confirm', async () => {
    const user = userEvent.setup();
    let items = [TEST];
    const server = operatorServer({
      'GET /api/v1/catalogue/tests': () => json(200, { items, total: items.length } satisfies Schemas['CataloguePage']),
      'POST /api/v1/admin/catalogue/tests': (c) => { const b = c.body as { code: string; name: string };
        const t = { ...TEST, id: 't2', code: b.code, name: b.name, loinc_code: null }; items = [...items, t]; return json(201, t); },
      'POST /api/v1/admin/catalogue/tests/CBC/retire': () => { items = items.map((t) => (t.code === 'CBC' ? { ...t, retired: true } : t));
        return json(200, { ...TEST, retired: true } satisfies Op['CatalogueTestOut']); },
    });
    renderAt('/operator/catalogue');
    await screen.findByText('Complete blood count');
    expect(new URL(server.called('GET /api/v1/catalogue/tests')[0]!.url, 'http://x').searchParams.get('include_retired')).toBe('true');
    await user.type(screen.getByLabelText(/^Code(?!s)/), 'vitd');
    await user.type(screen.getByLabelText(/^Name/), 'Vitamin D');
    await user.click(screen.getByRole('button', { name: 'Add the test' }));
    expect(await screen.findByText('VITD added.')).toBeInTheDocument();
    const add = server.called('POST /api/v1/admin/catalogue/tests')[0]!;
    expect(add.body).toEqual({ code: 'VITD', name: 'Vitamin D', specimen: 'WHOLE_BLOOD' });
    expect(add.headers.get('Idempotency-Key')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Retire CBC' }));
    const dialog = screen.getByRole('dialog', { name: 'Retire CBC?' });
    await user.click(within(dialog).getByRole('button', { name: 'Go back' }));
    expect(server.called('POST /api/v1/admin/catalogue/tests/CBC/retire')).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: 'Retire CBC' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, do it' }));
    await waitFor(() => expect(server.called('POST /api/v1/admin/catalogue/tests/CBC/retire')).toHaveLength(1));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Retire CBC' })).toBeNull());
  });

  test('catalogue_is_axe_clean', async () => {
    operatorServer({ 'GET /api/v1/catalogue/tests': () => json(200, { items: [TEST],
      total: 1 } satisfies Schemas['CataloguePage']) });
    const { container } = renderAt('/operator/catalogue');
    await screen.findByText('Complete blood count');
    await expectNoAxeViolations(container);
  });
});
