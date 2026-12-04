import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { criticalAlert, LAB_ORDER_ID, labOrder, labReport, labResults, labServer, OTHER_LAB } from '../../test/lab';
import { renderAt } from '../../test/render';
import { SENTINEL } from '../../test/sentinels';
import { json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const BASE = `/api/v1/lab/orders/${LAB_ORDER_ID}`;
const REPORT = labReport({ tests: ['CBC'] });
const REPORTED = labOrder({ status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'],
  reports: [{ id: REPORT.id, version: 1, kind: 'ORIGINAL', status: 'CURRENT', tests: ['CBC'], critical: false,
    created_at: REPORT.created_at }] });

function setup(order: ReturnType<typeof labOrder> = REPORTED, results: Schemas['ResultsOut'] = labResults({
  status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'], reports: [REPORT] }),
over: Record<string, Handler> = {}) {
  return labServer({
    [`GET ${BASE}`]: () => json(200, order),
    [`GET ${BASE}/results`]: () => json(200, results),
    'GET /api/v1/catalogue/tests': () => json(200, { items: [], total: 0 } satisfies Schemas['CataloguePage']),
    [`POST ${BASE}/report-files`]: () => json(201, { file_id: 'f0000000-0000-4000-8000-0000000000f2', size_bytes: 4096,
      sha256: 'ab' } satisfies Schemas['FileUploaded']),
    [`POST ${BASE}/reports/${REPORT.id}/correction`]: () => json(201, labReport({ id: 'a0000000-0000-4000-8000-000000000002',
      version: 2, kind: 'CORRECTION' })),
    [`POST ${BASE}/reports/${REPORT.id}/withdraw`]: () => json(200, REPORTED),
    [`POST ${BASE}/tests/HBA1C/not-performed`]: () => json(200, REPORTED),
    ...over,
  });
}

function pdf(name = 'report.pdf', type = 'application/pdf', size = 2048): File {
  const f = new File(['%PDF-1.4'], name, { type });
  Object.defineProperty(f, 'size', { value: size });
  return f;
}

describe('lab report corrections and withdrawals', () => {
  test('correction_needs_a_reason_from_the_list', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Correct report version 1' }));
    const form = screen.getByRole('form', { name: 'Correct report version 1' });
    await user.click(within(form).getByRole('button', { name: 'Send the correction' }));
    expect(within(form).getByText('Upload the report PDF first.')).toBeInTheDocument();
    expect(within(form).getByText('Choose a reason first.')).toBeInTheDocument();
    expect(server.called(`POST ${BASE}/reports/${REPORT.id}/correction`)).toHaveLength(0);
    // the reasons are the list, in words
    const select = within(form).getByRole('combobox', { name: /Why is it corrected/ });
    expect(within(select).getByRole('option', { name: 'A value was copied wrongly' })).toBeInTheDocument();
    await user.upload(within(form).getByLabelText('Report PDF'), pdf());
    await user.click(within(form).getByRole('button', { name: 'Upload the PDF' }));
    await within(form).findByText(/Uploaded: report.pdf/);
    await user.selectOptions(select, 'TRANSCRIPTION_ERROR');
    await user.type(within(form).getByLabelText(/Note/), 'HB typed as 1.35');
    // web review r2 (Z-6): critical is a yes/no with no default; the earlier version's values are sent back (editable)
    await user.click(within(form).getByRole('radio', { name: /No critical result/ }));
    await user.click(within(form).getByRole('button', { name: 'Send the correction' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Yes, send the correction' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports/${REPORT.id}/correction`)).toHaveLength(1));
    const call = server.called(`POST ${BASE}/reports/${REPORT.id}/correction`)[0]!;
    expect(call.body).toEqual({ file_id: 'f0000000-0000-4000-8000-0000000000f2', reason: 'TRANSCRIPTION_ERROR',
      critical: false, note: 'HB typed as 1.35', values: [{ test_code: 'HB', value_quantity: '13.50', unit: 'g/dL',
        reference_low: '12.0', reference_high: '15.5', flag: 'NORMAL' }] });
    expect(call.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
  });

  test('withdraw_explains_each_reason', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Withdraw report version 1' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByRole('radio', { name: /Entered for the wrong patient — this version AND every earlier version/ }))
      .not.toBeChecked();
    expect(within(dialog).getByRole('radio', { name: /Entered on the wrong order — this version AND every earlier/ })).toBeInTheDocument();
    expect(within(dialog).getByRole('radio', { name: /The wrong PDF was attached — only this version.*becomes current again/ })).toBeInTheDocument();
    expect(within(dialog).getByRole('radio', { name: /A duplicate of another report — only this version/ })).toBeInTheDocument();
    expect(within(dialog).getByRole('radio', { name: /Another reason/ })).toBeInTheDocument();
    expect(within(dialog).getByText(/cannot be taken back from apps that already fetched it/)).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Withdraw the report' })).toBeDisabled();   // no default reason
    await user.click(within(dialog).getByRole('radio', { name: /The wrong PDF was attached/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Withdraw the report' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports/${REPORT.id}/withdraw`)).toHaveLength(1));
    expect(server.called(`POST ${BASE}/reports/${REPORT.id}/withdraw`)[0]!.body).toEqual({ reason: 'WRONG_FILE' });
  });

  test('repeated_by_current_report_409_names_the_report_to_change_first', async () => {
    const user = userEvent.setup();
    setup(undefined, undefined, {
      [`POST ${BASE}/reports/${REPORT.id}/withdraw`]: () => refusal(409, 'REPEATED_BY_CURRENT_REPORT',
        'CBC is also printed in report v3. Correct or withdraw report v3 first.'),
    });
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Withdraw report version 1' }));
    const dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('radio', { name: /A duplicate of another report/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Withdraw the report' }));
    expect(await within(dialog).findByText('CBC is also printed in report v3. Correct or withdraw report v3 first.'))
      .toBeInTheDocument();
  });

  test('too_many_changes_429_text', async () => {
    const user = userEvent.setup();
    setup(undefined, undefined, {
      [`POST ${BASE}/reports/${REPORT.id}/withdraw`]: () => refusal(429, 'TOO_MANY_CHANGES', 'Too many corrections'),
    });
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Withdraw report version 1' }));
    const dialog = screen.getByRole('dialog');
    await user.click(within(dialog).getByRole('radio', { name: /Another reason/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Withdraw the report' }));
    expect(await within(dialog).findByText(/as many corrections and withdrawals today as the network allows/)).toBeInTheDocument();
  });

  test('not_performed_for_each_pending_test_with_reasons_even_with_nothing_reported', async () => {
    const user = userEvent.setup();
    const nothing = labOrder({ status: 'SAMPLE_COLLECTED' });
    const server = setup(nothing, labResults(), {
      [`POST ${BASE}/tests/CBC/not-performed`]: () => json(200, nothing),
    });
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    expect(await screen.findByRole('button', { name: 'Mark Complete blood count as not performed' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Mark HbA1c as not performed' }));
    const dialog = screen.getByRole('dialog');
    for (const words of ['The sample was not suitable', 'A new sample could not be collected', 'The patient did not come back',
      'The test is not available', 'Another reason']) {
      expect(within(dialog).getByRole('radio', { name: words })).toBeInTheDocument();
    }
    await user.click(within(dialog).getByRole('radio', { name: 'The sample was not suitable' }));
    await user.click(within(dialog).getByRole('button', { name: 'Mark it not performed' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/tests/HBA1C/not-performed`)).toHaveLength(1));
    expect(server.called(`POST ${BASE}/tests/HBA1C/not-performed`)[0]!.body).toEqual({ reason: 'SAMPLE_UNSUITABLE' });
  });

  test('another_labs_withdrawn_report_is_a_marker_without_download', async () => {
    const marker = labReport({ id: 'a0000000-0000-4000-8000-0000000000aa', status: 'WITHDRAWN', lab: OTHER_LAB, file_id: null,
      size_bytes: null, values: [], comment: null, withdrawn_at: '2026-12-02T06:00:00Z', withdrawal_reason: 'WRONG_PATIENT',
      withdrawal_note: SENTINEL });
    setup(labOrder({ status: 'SAMPLE_COLLECTED' }), labResults({ reports: [marker] }));
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    const art = await screen.findByTestId('report-1');
    expect(within(art).getByText(/Withdrawn on 2 Dec 2026: Entered for the wrong patient/)).toBeInTheDocument();
    expect(within(art).getByText(/sent by another lab and withdrawn/)).toBeInTheDocument();
    expect(within(art).queryByRole('button', { name: /PDF/ })).toBeNull();
    expect(within(art).queryByRole('button', { name: /Correct|Withdraw/ })).toBeNull();
    expect(document.body.textContent).not.toContain(SENTINEL);
  });
});

describe('the lab critical box', () => {
  test('alert_box_unacknowledged_says_phone_the_clinic_with_raised_and_escalated_times', async () => {
    setup(labOrder({ critical_alert: criticalAlert({ escalated_at: '2026-12-03T06:31:00Z', escalated_to: 2 }) }));
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    const box = await screen.findByRole('alert');
    expect(box).toHaveTextContent('The clinic has NOT acknowledged this critical result yet. Phone the clinic now.');
    expect(within(box).getByText(/Raised/)).toHaveTextContent('Raised: 3 Dec 2026, 11:30 IST');
    expect(within(box).getByText(/Escalated: 2 people/)).toHaveTextContent('12:01 IST');
    expect(within(box).queryByRole('button')).toBeNull();     // nothing to dismiss
  });

  test('escalation_due_time_before_it_happens', async () => {
    setup(labOrder({ critical_alert: criticalAlert() }));
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    expect(await screen.findByText(/The clinic's admins are texted at/)).toHaveTextContent('12:00 IST');
  });

  test('escalation_reached_nobody_text', async () => {
    setup(labOrder({ critical_alert: criticalAlert({ escalated_at: '2026-12-03T06:31:00Z', escalation_reached_nobody: true }) }));
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    expect(await screen.findByText(/texts reached NOBODY at the clinic\. Phone the clinic yourself/)).toBeInTheDocument();
  });

  test('no_doctor_alert_offers_patient_contacted', async () => {
    const user = userEvent.setup();
    let acked = false;
    const server = setup(labOrder({ no_doctor: true, doctor: null }), undefined, {
      [`GET ${BASE}`]: () => json(200, labOrder({ no_doctor: true, doctor: null, critical_alert: criticalAlert({ no_doctor: true,
        ...(acked ? { acknowledged_at: '2026-12-03T06:10:00Z', acknowledged_role: 'LAB' } : {}) }) })),
      [`POST ${BASE}/critical-alerts/patient-contacted`]: () => { acked = true;
        return json(200, { acknowledged: 1, at: '2026-12-03T06:10:00Z', recorded_as: 'ACKNOWLEDGED' } satisfies Schemas['Acknowledged']); },
    });
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    const box = await screen.findByRole('alert');
    expect(box).toHaveTextContent(/Phone the PATIENT now/);
    await user.click(within(box).getByRole('button', { name: 'Patient contacted' }));
    expect(server.called(`POST ${BASE}/critical-alerts/patient-contacted`)).toHaveLength(0);   // asked first
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, we spoke to the patient' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/critical-alerts/patient-contacted`)).toHaveLength(1));
    expect(await screen.findByText(/Acknowledged by your lab \(patient contacted\) at/)).toBeInTheDocument();
  });

  test('a_doctor_order_offers_no_patient_contacted', async () => {
    setup(labOrder({ critical_alert: criticalAlert() }));
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    await screen.findByRole('alert');
    expect(screen.queryByRole('button', { name: 'Patient contacted' })).toBeNull();
  });

  test('overdue_marker', async () => {
    setup(labOrder({ overdue: true }));
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    expect(await screen.findByTestId('overdue')).toHaveTextContent('Overdue: the results are later than expected');
  });

  test('report_actions_are_axe_clean', async () => {
    const user = userEvent.setup();
    setup(labOrder({ status: 'REPORT_READY', critical_alert: criticalAlert() }));
    renderAt(`/lab/orders/${LAB_ORDER_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Correct report version 1' }));
    await expectNoAxeViolations(document.body);
  });
});

describe('own report by id', () => {
  test('own_report_by_id_after_the_order_moved', async () => {
    const user = userEvent.setup();
    const own = labReport({ status: 'WITHDRAWN', withdrawn_at: '2026-12-02T06:00:00Z', withdrawal_reason: 'WRONG_FILE',
      withdrawal_note: 'Scanned the wrong page' });
    const server = labServer({
      [`GET /api/v1/lab/reports/${own.id}`]: () => json(200, own),
      [`GET ${BASE}`]: () => refusal(404, 'ORDER_NOT_FOUND', 'No order with this id at your lab'),
      [`POST /api/v1/lab/reports/${own.id}/download-link`]: () => json(200, { url: '/api/v1/files/onf_abcdefghijklmnopqrstuvwxyz',
        expires_at: '2099-01-01T00:00:00Z' } satisfies Schemas['DownloadLink']),
      'GET /api/v1/catalogue/tests': () => json(200, { items: [], total: 0 } satisfies Schemas['CataloguePage']),
    });
    renderAt(`/lab/reports/${own.id}`);
    const art = await screen.findByTestId('report-1');
    // its own withdrawn report is shown WHOLE: values, note, and the PDF on a press
    expect(within(art).getByText('13.50 g/dL')).toBeInTheDocument();
    expect(within(art).getByText('Scanned the wrong page')).toBeInTheDocument();
    await user.click(within(art).getByRole('button', { name: 'Get the report PDF' }));
    await waitFor(() => expect(server.called(`POST /api/v1/lab/reports/${own.id}/download-link`)).toHaveLength(1));
    expect(await within(art).findByRole('link', { name: 'Open the PDF' })).toHaveAttribute('rel', 'noopener noreferrer');
    expect(server.called(`GET ${BASE}`)).toHaveLength(0);
    await expectNoAxeViolations(document.body);
  });

  test('a_bad_report_id_reads_nothing_and_the_finder_checks_the_shape', async () => {
    const user = userEvent.setup();
    const server = labServer({});
    const { router } = renderAt('/lab/reports/not-an-id');
    expect(await screen.findByText('No report with this id was sent by your lab.')).toBeInTheDocument();
    expect(server.calls.filter((c) => c.path.startsWith('/api/v1/lab/reports'))).toHaveLength(0);
    await user.type(screen.getByLabelText(/Report id/), 'abc');
    await user.click(screen.getByRole('button', { name: 'Open the report' }));
    expect(screen.getByText(/A report id has 36 characters/)).toBeInTheDocument();
    await user.clear(screen.getByLabelText(/Report id/));
    await user.type(screen.getByLabelText(/Report id/), 'A0000000-0000-4000-8000-000000000001');
    await user.click(screen.getByRole('button', { name: 'Open the report' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/lab/reports/a0000000-0000-4000-8000-000000000001'));
  });
});
