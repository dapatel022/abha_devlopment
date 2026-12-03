import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { expectNoAxeViolations } from '../../test/axe';
import { LAB_ID, memberRow, memberView, operatorServer } from '../../test/operator';
import { renderAt } from '../../test/render';
import { json, refusal } from '../../test/server';
import type { Op } from '../../text/operator';

afterEach(() => { vi.unstubAllGlobals(); });

const URL_OF = (u: string) => new URL(u, 'http://x');

describe('review queue and members', () => {
  test('review_queue_uses_needs_review_and_pages_with_the_after_param', async () => {
    const user = userEvent.setup();
    const server = operatorServer({
      'GET /api/v1/admin/members': (c) => {
        const q = URL_OF(c.url).searchParams;
        if (q.get('awaiting_verification') === 'true') return json(200, { items: [memberRow('m1', 'New Lab')],
          next_after: null } satisfies Op['MemberPage']);
        if (q.get('after') === 'CUR1') return json(200, { items: [memberRow('m3', 'Third Clinic', { kind: 'CLINIC' })],
          next_after: null } satisfies Op['MemberPage']);
        return json(200, { items: [memberRow('m2', 'Held Lab', { verification_status: 'APPROVED' })],
          next_after: 'CUR1' } satisfies Op['MemberPage']);
      },
    });
    renderAt('/operator/review');
    expect(await screen.findByRole('link', { name: 'New Lab' })).toHaveAttribute('href', '/operator/members/m1');
    expect(await screen.findByRole('link', { name: 'Held Lab' })).toBeInTheDocument();
    const needs = server.called('GET /api/v1/admin/members').map((c) => URL_OF(c.url).searchParams);
    expect(needs.some((q) => q.get('needs_review') === 'true')).toBe(true);
    expect(needs.some((q) => q.get('awaiting_verification') === 'true')).toBe(true);
    await user.click(screen.getByRole('button', { name: 'More' }));
    expect(await screen.findByRole('link', { name: 'Third Clinic' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Held Lab' })).toBeInTheDocument();   // the earlier page stays
    const last = URL_OF(server.called('GET /api/v1/admin/members').at(-1)!.url).searchParams;
    expect(last.get('after')).toBe('CUR1');
    expect(last.get('needs_review')).toBe('true');
    expect(last.get('offset')).toBeNull();
  });

  test('members_filters_use_the_api_parameters', async () => {
    const user = userEvent.setup();
    const server = operatorServer({ 'GET /api/v1/admin/members': () => json(200, { items: [memberRow('m1', 'Hill Lab')],
      next_after: null } satisfies Op['MemberPage']) });
    renderAt('/operator/members');
    await screen.findByRole('link', { name: 'Hill Lab' });
    await user.selectOptions(screen.getByLabelText('Kind'), 'LAB');
    await user.selectOptions(screen.getByLabelText('Decision'), 'APPROVED');
    await user.click(screen.getByLabelText('Only suspended members'));
    await user.click(screen.getByRole('button', { name: 'Show' }));
    await waitFor(() => expect(server.called('GET /api/v1/admin/members')).toHaveLength(2));
    const q = URL_OF(server.called('GET /api/v1/admin/members')[1]!.url).searchParams;
    expect([q.get('kind'), q.get('verification_status'), q.get('suspended')]).toEqual(['LAB', 'APPROVED', 'true']);
  });

  test('review_queue_is_axe_clean', async () => {
    operatorServer({ 'GET /api/v1/admin/members': () => json(200, { items: [memberRow('m1', 'New Lab')],
      next_after: null } satisfies Op['MemberPage']) });
    const { container } = renderAt('/operator/review');
    await screen.findAllByRole('link', { name: 'New Lab' });
    await expectNoAxeViolations(container);
  });
});

describe('member detail', () => {
  const route = `/operator/members/${LAB_ID}`;

  test('held_values_side_by_side_approved_then_pending', async () => {
    operatorServer({ [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, {
      kind: 'APP', webhook_url: 'https://old.example/hook', pending_webhook_url: 'https://new.example/hook',
      pending_changes: { hfr_id: 'IN2900000009' } })) });
    renderAt(route);
    const hook = await screen.findByTestId('held-webhook_url');
    const cells = within(hook).getAllByRole('cell').map((c) => c.textContent);
    expect(cells).toEqual(['https://old.example/hook', 'https://new.example/hook']);
    expect(within(screen.getByTestId('held-hfr_id')).getAllByRole('cell').map((c) => c.textContent))
      .toEqual(['IN2900000001', 'IN2900000009']);
    const heads = screen.getAllByRole('columnheader').map((h) => h.textContent);
    expect(heads.indexOf('Approved (in use now)')).toBeLessThan(heads.indexOf('Waiting for review'));
  });

  test('refuse_a_change_is_not_offered_and_says_suspend_is_the_only_stop', async () => {
    operatorServer({ [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, { pending_changes: { nabl_number: 'MC-1' } })) });
    renderAt(route);
    expect(await screen.findByText(/There is no "refuse this change" yet/)).toHaveTextContent(/suspend it/);
    expect(screen.queryByRole('button', { name: /refuse/i })).toBeNull();
  });

  test('reverification_fields_listed', async () => {
    operatorServer({ [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, {
      reverification_required: true, reverification_fields: ['legal_name', 'location'] })) });
    renderAt(route);
    const box = await screen.findByRole('heading', { name: 'Re-verification needed' });
    const list = within(box.closest('section')!).getAllByRole('listitem').map((l) => l.textContent);
    expect(list).toEqual(['Legal name', 'Location']);
  });

  test('decision_sends_the_profile_version_shown', async () => {
    const user = userEvent.setup();
    const server = operatorServer({
      [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, { verification_status: 'PENDING' })),
      [`POST /api/v1/admin/members/${LAB_ID}/verification`]: () => json(200, memberRow(LAB_ID, 'Hill Diagnostics', { verification_status: 'APPROVED' })),
    });
    renderAt(route);
    expect(await screen.findByTestId('decision-version')).toHaveTextContent('version 7');
    await user.click(screen.getByRole('checkbox', { name: /ce\.pdf/ }));
    await user.click(screen.getByRole('radio', { name: 'Approve' }));
    await user.type(screen.getByLabelText(/Note for the record/), 'Registration checked');
    await user.click(screen.getByRole('button', { name: 'Record the decision' }));
    // Asked first, naming the member (web review r1, UX-11).
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, record it' }));
    await waitFor(() => expect(server.called(`POST /api/v1/admin/members/${LAB_ID}/verification`)).toHaveLength(1));
    expect(server.called(`POST /api/v1/admin/members/${LAB_ID}/verification`)[0]!.body).toEqual({ decision: 'APPROVE',
      note: 'Registration checked', evidence_ids: ['e0000000-0000-4000-8000-000000000001'], profile_version: 7 });
  });

  test('version_409_rereads_and_says_it_changed', async () => {
    const user = userEvent.setup();
    let version = 7;
    const server = operatorServer({
      [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({ profile_version: version })),
      [`POST /api/v1/admin/members/${LAB_ID}/verification`]: () => { version = 8;
        return refusal(409, 'PROFILE_CHANGED', "The member's details changed since you looked; review them again"); },
    });
    renderAt(route);
    await user.click(await screen.findByRole('radio', { name: 'Approve' }));
    await user.type(screen.getByLabelText(/Note for the record/), 'Checked');
    await user.click(screen.getByRole('button', { name: 'Record the decision' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, record it' }));
    expect(await screen.findByText(/changed since you looked\. They have been read again/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('decision-version')).toHaveTextContent('version 8'));
    expect(server.called(`GET /api/v1/admin/members/${LAB_ID}`)).toHaveLength(2);
    expect(screen.getByRole('button', { name: 'Record the decision' })).toBeDisabled();   // the form starts again
  });

  test('reject_offered_only_while_pending', async () => {
    operatorServer({ [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView()) });
    renderAt(route);
    await screen.findByRole('radio', { name: 'Approve' });
    expect(screen.queryByRole('radio', { name: 'Reject' })).toBeNull();
    expect(screen.getByText(/Reject is offered only while/)).toBeInTheDocument();
  });

  test('reject_offered_while_pending', async () => {
    operatorServer({ [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, { verification_status: 'PENDING' })) });
    renderAt(route);
    expect(await screen.findByRole('radio', { name: 'Reject' })).toBeInTheDocument();
  });

  test('accredited_only_from_nabl_verified', async () => {
    const user = userEvent.setup();
    let verified = false;
    const server = operatorServer({
      [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({ evidence: [{ id: 'e2', kind: 'NABL_CERTIFICATE',
        document_name: 'nabl.pdf', content_type: 'application/pdf', size_bytes: 9, sha256: null, created_at: '2026-12-01T05:00:00Z',
        doctor_id: null, added_by_actor_type: 'DASHBOARD_USER', source: 'MEMBER' }] }, { nabl_number: 'MC-1234', nabl_verified: verified })),
      [`POST /api/v1/admin/members/${LAB_ID}/nabl-verification`]: () => { verified = true; return json(200, memberRow(LAB_ID, 'Hill')); },
    });
    renderAt(route);
    expect(await screen.findByText(/NOT shown as accredited/)).toBeInTheDocument();
    expect(screen.queryByText(/Accredited \(NABL\) — checked/)).toBeNull();
    const check = screen.getByRole('button', { name: 'Record that the NABL certificate was checked' });
    expect(check).toBeDisabled();
    await user.click(screen.getByRole('checkbox', { name: /nabl\.pdf/ }));
    await user.click(check);
    // Asked first: the lab list then shows the lab as accredited (web review r1, UX-11).
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, record it' }));
    expect(await screen.findByText(/Accredited \(NABL\) — checked by the network/)).toBeInTheDocument();
    expect(server.called(`POST /api/v1/admin/members/${LAB_ID}/nabl-verification`)[0]!.body).toEqual({ evidence_ids: ['e2'], profile_version: 7 });
  });

  test('hfr_id_in_use_409_explained', async () => {
    const user = userEvent.setup();
    operatorServer({
      [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, { pending_changes: { hfr_id: 'IN2900000009' } })),
      [`POST /api/v1/admin/members/${LAB_ID}/verification`]: () => refusal(409, 'HFR_ID_IN_USE', 'Another approved lab already holds this HFR id'),
    });
    renderAt(route);
    await user.click(await screen.findByRole('radio', { name: 'Approve' }));
    await user.type(screen.getByLabelText(/Note for the record/), 'Checked');
    await user.click(screen.getByRole('button', { name: 'Record the decision' }));
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, record it' }));
    expect(await within(screen.getByRole('dialog')).findByRole('alert')).toHaveTextContent(/One HFR id belongs to one approved lab/);
  });

  test('member_detail_is_axe_clean', async () => {
    operatorServer({ [`GET /api/v1/admin/members/${LAB_ID}`]: () => json(200, memberView({}, { pending_changes: { hfr_id: 'IN2' },
      reverification_fields: ['city'], reverification_required: true })) });
    const { container } = renderAt(route);
    await screen.findByTestId('decision-version');
    await expectNoAxeViolations(container);
  });
});
