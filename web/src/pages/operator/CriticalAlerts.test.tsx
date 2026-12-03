import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { OperatorCriticalAlert, OperatorCriticalAlerts } from '../../api/admin-types';
import { expectNoAxeViolations } from '../../test/axe';
import { operatorServer } from '../../test/operator';
import { renderAt } from '../../test/render';
import { json } from '../../test/server';
import type { Op } from '../../text/operator';

afterEach(() => { vi.unstubAllGlobals(); });

const DOC: OperatorCriticalAlert = { order_id: '0d0d0d0d-0000-4000-8000-000000000001', reason: 'UNREACHED', since: '2026-12-03T08:35:00Z', kind: 'DOCTOR_ORDER' };
const FAM: OperatorCriticalAlert = { order_id: 'fa0fa0fa-0000-4000-8000-000000000002', reason: 'FAILING', since: '2026-12-03T09:05:00Z', kind: 'NO_DOCTOR' };

describe('critical alerts for the operator', () => {
  test('listed_prominently_with_kind_reason_and_since_in_ist', async () => {
    operatorServer({ 'GET /api/v1/admin/critical-alerts': () => json(200,
      { items: [DOC, FAM] } satisfies OperatorCriticalAlerts) });
    renderAt('/operator/critical-alerts');
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveClass('tone-critical');
    expect(within(alert).getByRole('heading', { name: '2 critical results have reached nobody' })).toBeInTheDocument();
    const rows = screen.getAllByRole('row').slice(1).map((r) => within(r).getAllByRole('cell').slice(0, 4).map((c) => c.textContent?.trim()));
    expect(rows).toEqual([
      [DOC.order_id, "A doctor's order", 'The escalation reached nobody', '3 Dec 2026, 14:05 IST'],
      [FAM.order_id, "No doctor (a family app's order)", 'The escalation keeps failing', '3 Dec 2026, 14:35 IST'],
    ]);
  });

  test('no_doctor_rows_offer_patient_contacted_with_the_three_reasons', async () => {
    const user = userEvent.setup();
    let items = [DOC, FAM];
    const server = operatorServer({
      'GET /api/v1/admin/critical-alerts': () => json(200, { items } satisfies OperatorCriticalAlerts),
      [`POST /api/v1/admin/critical-alerts/${FAM.order_id}/patient-contacted`]: () => { items = [DOC];
        return json(200, { acknowledged: 1, at: '2026-12-03T09:10:00Z',
          recorded_as: 'ACKNOWLEDGED' } satisfies Op['Acknowledged']); },
    });
    renderAt('/operator/critical-alerts');
    const row = (await screen.findByText(FAM.order_id)).closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Patient contacted' }));
    const dialog = screen.getByRole('dialog', { name: 'Record that the patient was reached' });
    expect(within(dialog).getAllByRole('radio').map((r) => r.parentElement?.textContent?.trim())).toEqual([
      'I confirmed with the lab that it reached the patient', "I reached the app's account holder",
      'The patient confirmed they are getting care']);
    for (const r of within(dialog).getAllByRole('radio')) expect(r).not.toBeChecked();
    await user.click(within(dialog).getByRole('button', { name: 'Record it' }));
    expect(server.called(`POST /api/v1/admin/critical-alerts/${FAM.order_id}/patient-contacted`)).toHaveLength(0);
    await user.click(within(dialog).getByRole('radio', { name: /account holder/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Record it' }));
    await waitFor(() => expect(server.called(`POST /api/v1/admin/critical-alerts/${FAM.order_id}/patient-contacted`)).toHaveLength(1));
    expect(server.called(`POST /api/v1/admin/critical-alerts/${FAM.order_id}/patient-contacted`)[0]!.body)
      .toEqual({ reason: 'OPERATOR_REACHED_ACCOUNT_HOLDER' });
    expect(await screen.findByText('Recorded. The alert is closed.')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText(FAM.order_id)).toBeNull());
  });

  test('doctor_rows_offer_no_close_and_explain_who_closes', async () => {
    operatorServer({ 'GET /api/v1/admin/critical-alerts': () => json(200, { items: [DOC] } satisfies OperatorCriticalAlerts) });
    renderAt('/operator/critical-alerts');
    const row = (await screen.findByText(DOC.order_id)).closest('tr')!;
    expect(within(row).queryByRole('button')).toBeNull();
    expect(within(row).getByText(/Only the ordering doctor or a clinic admin can close this/)).toBeInTheDocument();
  });

  test('empty_list_text', async () => {
    operatorServer({ 'GET /api/v1/admin/critical-alerts': () => json(200, { items: [] } satisfies OperatorCriticalAlerts) });
    renderAt('/operator/critical-alerts');
    expect(await screen.findByText('No critical result is waiting for the network team.')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  test('critical_alerts_are_axe_clean', async () => {
    operatorServer({ 'GET /api/v1/admin/critical-alerts': () => json(200,
      { items: [DOC, FAM] } satisfies OperatorCriticalAlerts) });
    const { container } = renderAt('/operator/critical-alerts');
    await screen.findByText(DOC.order_id);
    await expectNoAxeViolations(container);
  });
});
