/**
 * Web review round 3 — the lab's order page, report and correction forms (rulings AA-2..AA-5, AA-7, AA-9; UX3-2..UX3-6,
 * UX3-8..UX3-13, API3-1, API3-8). Fixtures follow the API's real shapes; re-reads answer LATE (DONT-DO #132).
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { setCredentialSource } from '../../api/client';
import type { Schemas } from '../../api/types';
import { criticalAlert, LAB_ORDER_ID, labOrder, labReport, labResults, labServer } from '../../test/lab';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';
import { emptyDraft, ReportForm } from './ReportForm';

afterEach(() => { vi.unstubAllGlobals(); });

const PATH = `/lab/orders/${LAB_ORDER_ID}`;
const BASE = `/api/v1/lab/orders/${LAB_ORDER_ID}`;
const FILE_ID = 'f0000000-0000-4000-8000-0000000000f7';
const R1 = 'a0000000-0000-4000-8000-000000000001';
const R2 = 'a0000000-0000-4000-8000-000000000002';
const DELAY = 60;
type U = ReturnType<typeof userEvent.setup>;

function cat(code: string, name: string, components: string[] = []): Schemas['CatalogueTestOut'] {
  return { id: `t-${code}`, code, name, components, is_panel: components.length > 0, loinc_code: null, retired: false,
    specimen: 'WHOLE_BLOOD', family_rule: 'ALLOWED' };
}
const CATALOGUE = [cat('CBC', 'Complete blood count', ['HB', 'WBC']), cat('HB', 'Haemoglobin'), cat('WBC', 'White cells'),
  cat('HBA1C', 'HbA1c'), cat('K', 'Potassium')];

function late(r: () => Response, ms = DELAY): Promise<Response> {
  return new Promise((ok) => { setTimeout(() => ok(r()), ms); });
}

/** A lab page: the order (and results) read again LATE after the first read; `seq` the change poll's answer. */
function setup(state: { order: () => Schemas['LabOrderOut']; results?: () => Schemas['ResultsOut']; seq?: () => number },
  over: Record<string, Handler> = {}, opts: { orderDelay?: number } = {}) {
  let orderReads = 0;
  let resultReads = 0;
  const results = state.results ?? (() => { const o = state.order(); return labResults({ status: o.status,
    tests_pending: o.tests_pending, tests_reported: o.tests_reported, tests_not_performed: o.tests_not_performed }); });
  return labServer({
    [`GET ${BASE}`]: () => { orderReads += 1; return orderReads === 1 ? json(200, state.order())
      : late(() => json(200, state.order()), opts.orderDelay ?? DELAY); },
    [`GET ${BASE}/results`]: () => { resultReads += 1; return resultReads === 1 ? json(200, results())
      : late(() => json(200, results())); },
    [`GET ${BASE}/seq`]: () => json(200, { event_seq: state.seq?.() ?? 4 } satisfies Schemas['LabOrderSeq']),
    'GET /api/v1/catalogue/tests': () => json(200, { items: CATALOGUE, total: CATALOGUE.length } satisfies Schemas['CataloguePage']),
    'GET /api/v1/lab/orders/alert-counts': () => json(200, { critical_open: 1, new_orders: 0, overdue: 0 } satisfies Schemas['LabAlertCounts']),
    [`POST ${BASE}/report-files`]: () => json(201, { file_id: FILE_ID, size_bytes: 2048, sha256: 'ab' } satisfies Schemas['FileUploaded']),
    ...over,
  });
}

function pdf(name = 'report.pdf'): File {
  const f = new File(['%PDF-1.7'], name, { type: 'application/pdf' });
  Object.defineProperty(f, 'size', { value: 2048 });
  return f;
}

async function uploaded(user: U, box: HTMLElement, name = 'report.pdf') {
  await user.upload(within(box).getByLabelText('Report PDF'), pdf(name));
  await user.click(within(box).getByRole('button', { name: 'Upload the PDF' }));
  await within(box).findByText(new RegExp(`Uploaded: ${name}`));
}

async function aValue(user: U, box: HTMLElement, n: number, code: string, quantity: string, flag = '', range = ['3.5', '5.0']) {
  await user.click(within(box).getByRole('button', { name: 'Add a value' }));
  const value = within(box).getByRole('group', { name: `Value ${n}` });
  await user.selectOptions(within(value).getByRole('combobox', { name: /^Test/ }), code);
  await user.type(within(value).getByLabelText(/Number, exactly as printed/), quantity);
  if (range[0]) await user.type(within(value).getByLabelText(/Range from/), range[0]);
  if (range[1]) await user.type(within(value).getByLabelText(/Range to/), range[1]);
  if (flag) await user.selectOptions(within(value).getByRole('combobox', { name: /flag/ }), flag);
  return value;
}

function visible() {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
  document.dispatchEvent(new Event('visibilitychange'));
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
  document.dispatchEvent(new Event('visibilitychange'));
}

const K_ORDER = labOrder({ status: 'IN_TESTING', tests: [{ code: 'K', name: 'Potassium' }, { code: 'HBA1C', name: 'HbA1c' }],
  tests_pending: ['K', 'HBA1C'] });

async function potassiumReport(user: U, flag: string, quantity = '7.2', tick = false) {
  const box = await screen.findByRole('form', { name: 'Send a report' });
  await uploaded(user, box);
  await user.click(within(box).getByRole('checkbox', { name: /Potassium/ }));
  await aValue(user, box, 1, 'K', quantity, flag);
  if (tick) await user.click(within(box).getByRole('checkbox', { name: /holds a CRITICAL result/ }));
  await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
  await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
  return box;
}

// The earlier version a correction starts from: potassium 4.2 (3.5–5.0), flagged NORMAL by the lab.
function kReport(over: Partial<Schemas['ValueOut']> = {}, report: Partial<Schemas['ReportOut']> = {}): Schemas['ReportOut'] {
  return labReport({ id: R1, tests: ['K'], values: [{ test_code: 'K', analyte: null, loinc_code: null, value_quantity: '4.2',
    comparator: null, value_text: null, unit: 'mmol/L', reference_low: '3.5', reference_high: '5.0', reference_text: null,
    flag: 'NORMAL', interpretation: 'N', comment: null, ...over }], ...report });
}
const REPORTED = labOrder({ status: 'REPORT_READY', tests: [{ code: 'K', name: 'Potassium' }, { code: 'HBA1C', name: 'HbA1c' }],
  tests_reported: ['K'], tests_pending: ['HBA1C'] });

function correctionSetup(v1: Schemas['ReportOut'], over: Record<string, Handler> = {}, results?: () => Schemas['ResultsOut']) {
  return setup({ order: () => REPORTED, results: results ?? (() => labResults({ status: 'REPORT_READY', tests_reported: ['K'],
    tests_pending: ['HBA1C'], reports: [v1] })) }, {
    [`POST ${BASE}/reports/${R1}/correction`]: () => json(201, labReport({ id: R2, version: 2 })),
    ...over,
  });
}

async function openCorrection(user: U) {
  await user.click(await screen.findByRole('button', { name: 'Correct report version 1' }));
  return screen.findByRole('form', { name: 'Correct report version 1' });
}

async function fillCorrection(user: U, form: HTMLElement, answer: 'Yes' | 'No') {
  await uploaded(user, form, 'fixed.pdf');
  await user.selectOptions(within(form).getByRole('combobox', { name: /Why is it corrected/ }), 'VALUE_ERROR');
  await user.click(within(form).getByRole('radio', { name: answer === 'Yes' ? /Yes — it holds a critical result/ : 'No critical result' }));
}

// =================================================================================================== AA-2
describe('AA-2: flags agree with the numbers and with the critical answer', () => {
  test('changing_a_prefilled_value_clears_its_flag', async () => {
    const user = userEvent.setup();
    correctionSetup(kReport());
    renderAt(PATH);
    const form = await openCorrection(user);
    const value = within(form).getByRole('group', { name: 'Value 1' });
    const flag = within(value).getByRole('combobox', { name: /flag/ });
    expect(flag).toHaveValue('NORMAL');
    const number = within(value).getByLabelText(/Number, exactly as printed/);
    await user.clear(number);
    await user.type(number, '7.2');
    expect(flag).toHaveValue('');
    expect(within(value).getByText('Choose the flag again: the value changed (was: Normal).')).toBeInTheDocument();
  });

  test('normal_flag_outside_the_range_is_questioned', async () => {
    const user = userEvent.setup();
    const server = setup({ order: () => K_ORDER }, { [`POST ${BASE}/reports`]: () => json(201, labReport()) });
    renderAt(PATH);
    await potassiumReport(user, 'NORMAL');
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('Value 1 — Potassium: 7.2 is above the range you typed (3.5–5.0), but its flag is Normal.');
    expect(server.called(`POST ${BASE}/reports`)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Send as typed' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
    expect((server.called(`POST ${BASE}/reports`)[0]!.body as Schemas['ReportIn']).values?.[0]?.flag).toBe('NORMAL');
  });

  test('normal_flag_outside_the_range_is_questioned_in_the_correction', async () => {
    const user = userEvent.setup();
    const server = correctionSetup(kReport());
    renderAt(PATH);
    const form = await openCorrection(user);
    const value = within(form).getByRole('group', { name: 'Value 1' });
    const number = within(value).getByLabelText(/Number, exactly as printed/);
    await user.clear(number);
    await user.type(number, '7.2');
    await user.selectOptions(within(value).getByRole('combobox', { name: /flag/ }), 'NORMAL');
    await fillCorrection(user, form, 'No');
    await user.click(within(form).getByRole('button', { name: 'Send the correction' }));
    expect(await screen.findByRole('dialog')).toHaveTextContent('Value 1 — Potassium: 7.2 is above the range you typed '
      + '(3.5–5.0), but its flag is Normal.');
    expect(server.called(`POST ${BASE}/reports/${R1}/correction`)).toHaveLength(0);
  });

  test('low_flag_above_the_range_is_questioned', async () => {
    const user = userEvent.setup();
    setup({ order: () => K_ORDER });
    renderAt(PATH);
    await potassiumReport(user, 'LOW');
    expect(await screen.findByRole('dialog')).toHaveTextContent('but its flag is Low.');
  });

  test('high_flag_below_the_range_is_questioned', async () => {
    const user = userEvent.setup();
    setup({ order: () => K_ORDER });
    renderAt(PATH);
    await potassiumReport(user, 'HIGH', '2.1');
    expect(await screen.findByRole('dialog')).toHaveTextContent('2.1 is below the range you typed (3.5–5.0), but its flag is High.');
  });

  test('abnormal_flag_is_never_asked_about', async () => {
    // Guard: a flag on the side it names (HIGH above, ABNORMAL anywhere) goes straight on.
    const user = userEvent.setup();
    const server = setup({ order: () => K_ORDER }, { [`POST ${BASE}/reports`]: () => json(201, labReport()) });
    renderAt(PATH);
    await potassiumReport(user, 'HIGH');
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  test('no_critical_answer_with_a_critical_flag_is_refused_naming_the_value: report form', async () => {
    const user = userEvent.setup();
    const server = setup({ order: () => K_ORDER }, { [`POST ${BASE}/reports`]: () => json(201, labReport()) });
    renderAt(PATH);
    const box = await potassiumReport(user, 'CRITICAL_HIGH');
    expect(await within(box).findByText(/Potassium is flagged Critical high — a report with a critical flag IS a critical result/))
      .toBeInTheDocument();
    expect(server.called(`POST ${BASE}/reports`)).toHaveLength(0);
    await user.click(within(box).getByRole('checkbox', { name: /holds a CRITICAL result/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
    expect((server.called(`POST ${BASE}/reports`)[0]!.body as Schemas['ReportIn']).critical).toBe(true);
  });

  test('no_critical_answer_with_a_critical_flag_is_refused_naming_the_value: correction', async () => {
    // API3-1: the pre-filled CRITICAL_HIGH with "No critical result" is refused; the body sent after changing the flag
    // never has critical:false with a critical flag.
    const user = userEvent.setup();
    const server = correctionSetup(kReport({ value_quantity: '7.2', flag: 'CRITICAL_HIGH', interpretation: 'HH' },
      { critical: true, critical_ticked: true }));
    renderAt(PATH);
    const form = await openCorrection(user);
    await fillCorrection(user, form, 'No');
    await user.click(within(form).getByRole('button', { name: 'Send the correction' }));
    expect(await within(form).findByText('Potassium is flagged Critical high — change its flag or answer Yes.')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).toBeNull();
    const value = within(form).getByRole('group', { name: 'Value 1' });
    await user.selectOptions(within(value).getByRole('combobox', { name: /flag/ }), 'HIGH');
    await user.click(within(form).getByRole('button', { name: 'Send the correction' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Yes, send the correction' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports/${R1}/correction`)).toHaveLength(1));
    const body = server.called(`POST ${BASE}/reports/${R1}/correction`)[0]!.body as Schemas['CorrectionIn'];
    expect(body.critical).toBe(false);
    expect(body.values?.map((v) => v.flag)).toEqual(['HIGH']);
  });

  test('yes_with_no_critical_flag_is_allowed', async () => {
    // Guard: the PDF may hold the critical value — "Yes" without a critical flag is sent as before.
    const user = userEvent.setup();
    const server = setup({ order: () => K_ORDER }, { [`POST ${BASE}/reports`]: () => json(201, labReport()) });
    renderAt(PATH);
    await potassiumReport(user, 'NORMAL', '4.2', true);
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
    expect((server.called(`POST ${BASE}/reports`)[0]!.body as Schemas['ReportIn']).critical).toBe(true);
  });
});

// =================================================================================================== UX3-9
test('choose_flag_moves_focus_to_the_named_values_flag', async () => {
  const user = userEvent.setup();
  setup({ order: () => K_ORDER });
  renderAt(PATH);
  const box = await screen.findByRole('form', { name: 'Send a report' });
  await uploaded(user, box);
  await user.click(within(box).getByRole('checkbox', { name: /Potassium/ }));
  await aValue(user, box, 1, 'K', '4.2', 'NORMAL');
  await aValue(user, box, 2, 'K', '7.2');
  await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
  await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
  const dialog = await screen.findByRole('dialog');
  expect(dialog).toHaveTextContent('Value 2 — Potassium: 7.2 is above');
  await user.click(within(dialog).getByRole('button', { name: 'Go back and choose the flag' }));
  const second = within(box).getByRole('group', { name: 'Value 2' });
  await waitFor(() => expect(document.activeElement).toBe(within(second).getByRole('combobox', { name: /flag/ })));
});

// =================================================================================================== AA-3
describe('AA-3: a kept draft is reconciled with the order', () => {
  test('a_test_reported_meanwhile_leaves_the_draft_and_is_named', async () => {
    const user = userEvent.setup();
    let order = labOrder({ status: 'SAMPLE_COLLECTED' });
    let results = labResults({ status: 'SAMPLE_COLLECTED' });
    let seq = 4;
    const server = setup({ order: () => order, results: () => results, seq: () => seq },
      { [`POST ${BASE}/reports`]: () => json(201, labReport({ id: 'a0000000-0000-4000-8000-0000000000a9', version: 2 })) });
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    await uploaded(user, box);
    await user.click(within(box).getByRole('checkbox', { name: /Complete blood count/ }));
    await user.click(within(box).getByRole('checkbox', { name: /HbA1c/ }));
    await aValue(user, box, 1, 'HB', '13.5', 'NORMAL', ['12.0', '15.5']);
    await aValue(user, box, 2, 'HBA1C', '5.2', 'NORMAL', ['4.0', '5.6']);
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    // A colleague attaches a CBC report (06:35 UTC = 12:05 IST).
    order = labOrder({ status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'] });
    results = labResults({ status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'],
      reports: [labReport({ created_at: '2026-12-03T06:35:00Z' })] });
    seq = 5;
    visible();
    const banner = (await screen.findByText(/^This order changed since/)).closest('.changed-banner') as HTMLElement;
    await user.click(within(banner).getByRole('button', { name: 'Reload the order' }));
    const removed = await screen.findByTestId('removed-tests');
    await waitFor(() => expect(removed).toHaveTextContent('Complete blood count was reported at 12:05 IST by your lab — your '
      + 'typed values for it are not sent and are shown here to compare.'));
    expect(removed).toHaveTextContent('13.5');
    const again = screen.getByRole('form', { name: 'Send a report' });
    expect(within(again).queryByRole('checkbox', { name: /Complete blood count/ })).toBeNull();
    // UX3-13: the identity tick was given for another set of tests — asked again.
    expect(within(again).getByRole('checkbox', { name: /This report is for/ })).not.toBeChecked();
    await user.click(within(again).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(again).getByRole('button', { name: 'Attach the report to this order' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
    const body = server.called(`POST ${BASE}/reports`)[0]!.body as Schemas['ReportIn'];
    expect(body.tests).toEqual(['HBA1C']);
    expect(body.values?.map((v) => v.test_code)).toEqual(['HBA1C']);
  });

  test('draft_on_an_order_completed_meanwhile_is_not_silently_dropped', async () => {
    const user = userEvent.setup();
    let order = labOrder({ status: 'SAMPLE_COLLECTED' });
    let seq = 4;
    setup({ order: () => order, seq: () => seq });
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    await uploaded(user, box);
    await user.click(within(box).getByRole('checkbox', { name: /HbA1c/ }));
    await aValue(user, box, 1, 'HBA1C', '5.2', '', ['4.0', '5.6']);
    order = labOrder({ status: 'COMPLETED', tests_reported: ['CBC', 'HBA1C'], tests_pending: [] });
    seq = 5;
    visible();
    const banner = (await screen.findByText(/^This order changed since/)).closest('.changed-banner') as HTMLElement;
    await user.click(within(banner).getByRole('button', { name: 'Reload the order' }));
    expect(await screen.findByRole('heading', { name: 'Your typed report could not be sent' })).toBeInTheDocument();
    expect(screen.queryByRole('form', { name: 'Send a report' })).toBeNull();
    expect(await screen.findByText(/HbA1c was reported meanwhile/)).toBeInTheDocument();
  });
});

// =================================================================================================== AA-4
test('correction_confirms_naming_patient_order_and_version', async () => {
  const user = userEvent.setup();
  const server = correctionSetup(kReport());
  renderAt(PATH);
  const form = await openCorrection(user);
  await fillCorrection(user, form, 'No');
  await user.click(within(form).getByRole('button', { name: 'Send the correction' }));
  const dialog = await screen.findByRole('dialog', { name: 'Send the correction for Meera Iyer, order ABCD-1234, replacing report version 1?' });
  expect(dialog).toHaveTextContent('fixed.pdf');
  expect(server.called(`POST ${BASE}/reports/${R1}/correction`)).toHaveLength(0);
  await user.click(within(dialog).getByRole('button', { name: 'Yes, send the correction' }));
  await waitFor(() => expect(server.called(`POST ${BASE}/reports/${R1}/correction`)).toHaveLength(1));
});

// =================================================================================================== AA-5
describe('AA-5: typed reports are guarded on leaving', () => {
  test('leaving_with_a_typed_report_asks_first: nav link', async () => {
    const user = userEvent.setup();
    setup({ order: () => labOrder({ status: 'SAMPLE_COLLECTED' }) }, { 'GET /api/v1/lab/orders': () => json(200, { items: [], total: 0, limit: 50, offset: 0 } satisfies Schemas['LabOrderPage']) });
    const { router } = renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    await user.click(within(box).getByRole('checkbox', { name: /HbA1c/ }));
    await user.click(screen.getByRole('link', { name: 'Lab orders' }));
    expect(await screen.findByRole('dialog', { name: 'Leave without saving?' })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(PATH);
  });

  test('leaving_with_a_typed_report_asks_first: banner link', async () => {
    const user = userEvent.setup();
    setup({ order: () => labOrder({ status: 'SAMPLE_COLLECTED' }) });
    const { router } = renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    await user.click(within(box).getByRole('checkbox', { name: /HbA1c/ }));
    await user.click(await screen.findByRole('link', { name: 'Show the orders with an open critical result' }));
    expect(await screen.findByRole('dialog', { name: 'Leave without saving?' })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(PATH);
  });

  test('leaving_with_a_typed_correction_asks_first', async () => {
    const user = userEvent.setup();
    correctionSetup(kReport());
    const { router } = renderAt(PATH);
    const form = await openCorrection(user);
    await user.selectOptions(within(form).getByRole('combobox', { name: /Why is it corrected/ }), 'VALUE_ERROR');
    await user.click(screen.getByRole('link', { name: 'Lab orders' }));
    expect(await screen.findByRole('dialog', { name: 'Leave without saving?' })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(PATH);
  });

  test('an_untouched_page_leaves_without_asking', async () => {
    // Guard: nothing typed, nothing asked (kills a guard that is always on).
    const user = userEvent.setup();
    setup({ order: () => labOrder({ status: 'SAMPLE_COLLECTED' }) }, { 'GET /api/v1/lab/orders': () => json(200, { items: [], total: 0, limit: 50, offset: 0 } satisfies Schemas['LabOrderPage']) });
    const { router } = renderAt(PATH);
    await screen.findByRole('form', { name: 'Send a report' });
    await user.click(screen.getByRole('link', { name: 'Lab orders' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/lab/orders'));
    expect(screen.queryByRole('dialog', { name: 'Leave without saving?' })).toBeNull();
  });
});

// =================================================================================================== UX3-8
test('lab_banner_stays_until_the_reread_answers', async () => {
  const user = userEvent.setup();
  let seq = 4;
  const server = setup({ order: () => labOrder({ status: 'SAMPLE_COLLECTED' }), seq: () => seq }, {}, { orderDelay: 300 });
  renderAt(PATH);
  await screen.findByRole('form', { name: 'Send a report' });
  await waitFor(() => expect(server.called(`GET ${BASE}/seq`).length).toBeGreaterThanOrEqual(1));    // the baseline
  seq = 5;
  visible();
  const banner = (await screen.findByText(/^This order changed since/)).closest('.changed-banner') as HTMLElement;
  await user.click(within(banner).getByRole('button', { name: 'Reload the order' }));
  expect(screen.getByText(/^This order changed since/)).toBeInTheDocument();
  expect(within(banner).getByText('Reading the order again…')).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByText(/^This order changed since/)).toBeNull(), { timeout: 3000 });
});

// =================================================================================================== UX3-10, AA-7
describe('the critical box', () => {
  test('patient_contacted_dialog_names_the_patient_and_reference', async () => {
    const user = userEvent.setup();
    setup({ order: () => labOrder({ status: 'REPORT_READY', no_doctor: true, tests_reported: ['CBC'], tests_pending: ['HBA1C'],
      critical_alert: criticalAlert({ no_doctor: true }) }) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Patient contacted' }));
    expect(await screen.findByRole('dialog')).toHaveTextContent('Order ABCD-1234 for Meera Iyer.');
  });

  test('the_clinic_phone_is_labelled_as_the_clinics_registered_contact_number', async () => {
    setup({ order: () => labOrder({ status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'],
      critical_alert: criticalAlert(), clinic_phone: '+919812300099' }) });
    renderAt(PATH);
    const box = await screen.findByTestId('lab-alert');
    expect(within(box).getByRole('link', { name: /the clinic's registered contact number/ })).toHaveAttribute('href', 'tel:+919812300099');
  });
});

// =================================================================================================== UX3-11
describe('wording that promises only what the system does (UX3-11)', () => {
  test('the_report_forms_critical_hint_on_a_no_doctor_order_names_the_patient_and_the_app', async () => {
    setup({ order: () => labOrder({ status: 'SAMPLE_COLLECTED', no_doctor: true, doctor: null, clinic: null,
      ordered_through: { id: 'a0000000-0000-4000-8000-0000000000aa', name: 'Family App' } }) });
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    expect(within(box).getByText(/This order has no doctor: the patient and the family app are told at once/)).toBeInTheDocument();
    expect(within(box).queryByText(/The ordering doctor is texted at once/)).toBeNull();
  });

  test('the_values_hint_never_says_the_network_flags_values', async () => {
    setup({ order: () => labOrder({ status: 'SAMPLE_COLLECTED' }) });
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    expect(within(box).queryByText(/the network flag critical ones/)).toBeNull();
    expect(within(box).getByText(/let the network raise an alert for values you flag critical/)).toBeInTheDocument();
  });
});

// =================================================================================================== UX3-12
test('correction_409_on_a_report_no_longer_current_keeps_the_message', async () => {
  const user = userEvent.setup();
  let corrected = false;
  const v1 = kReport();
  const server = correctionSetup(v1, {
    [`POST ${BASE}/reports/${R1}/correction`]: () => { corrected = true;
      return refusal(409, 'REPORT_NOT_CURRENT', 'Report v1 was already corrected; correct the newer version'); },
  }, () => (corrected ? labResults({ status: 'REPORT_READY', tests_reported: ['K'], tests_pending: ['HBA1C'], reports: [
    { ...v1, status: 'SUPERSEDED', superseded_at: '2026-12-03T07:00:00Z', superseded_by_report_id: R2 },
    kReport({ value_quantity: '4.4' }, { id: R2, version: 2, kind: 'CORRECTION', corrects_report_id: R1, correction_reason: 'VALUE_ERROR' })] })
    : labResults({ status: 'REPORT_READY', tests_reported: ['K'], tests_pending: ['HBA1C'], reports: [v1] })));
  renderAt(PATH);
  const form = await openCorrection(user);
  await fillCorrection(user, form, 'No');
  const note = within(form).getByLabelText(/^Note/);
  await user.type(note, 'Wrong unit typed');
  await user.click(within(form).getByRole('button', { name: 'Send the correction' }));
  await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Yes, send the correction' }));
  const stale = await screen.findByRole('alert', { name: 'Your correction of report version 1 was not sent' });
  expect(stale).toHaveTextContent('Report version 1 was changed by someone else meanwhile (it is now replaced by version 2)');
  expect(stale).toHaveTextContent('Report v1 was already corrected');
  await user.click(within(stale).getByRole('button', { name: 'Correct report version 2 with your typed values' }));
  const moved = await screen.findByRole('form', { name: 'Correct report version 2' });
  expect(within(moved).getByLabelText(/^Note/)).toHaveValue('Wrong unit typed');
  expect(server.called(`POST ${BASE}/reports/${R1}/correction`)).toHaveLength(1);
});

// =================================================================================================== AA-3 (second wall)
test('report_never_sends_a_test_without_a_visible_tick', async () => {
  // The form itself, given a draft that still holds a test the order no longer offers (before any reconciliation):
  // the body carries only the ticked tests it shows (kills R3-B9: the send's own filter removed).
  const user = userEvent.setup();
  const server = labServer({ [`POST ${BASE}/reports`]: () => json(201, labReport()) });
  // The form alone (no session provider): the API client is given a session the way the provider gives it.
  setCredentialSource({ session: () => ({ token: 'ons_test', membershipId: null }), patient: () => null });
  const order = labOrder({ status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'] });
  const draft = { ...emptyDraft(), file: { file_id: FILE_ID, size_bytes: 2048, sha256: 'ab' }, fileName: 'report.pdf',
    tests: ['CBC', 'HBA1C'], confirmed: true };
  render(<ReportForm order={order} ageSex="41 years, female" catalogue={CATALOGUE} hfr={false} draft={draft}
    onDraft={() => undefined} onSent={() => undefined} onConflict={() => undefined} />);
  await user.click(screen.getByRole('button', { name: 'Attach the report to this order' }));
  await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
  expect((server.called(`POST ${BASE}/reports`)[0]!.body as Schemas['ReportIn']).tests).toEqual(['HBA1C']);
});
