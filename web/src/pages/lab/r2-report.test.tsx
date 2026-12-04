/**
 * Web review round 2 — the lab's report and correction forms (rulings Z-1, Z-2, Z-4, Z-6, Z-7, Z-14; UX2-1, UX2-4,
 * UX2-8, UX2-9, UX2-11, UX2-12, API2-15, API2-18). Fixtures follow the API's real shapes: a cumulative report has no
 * values for the tests it repeats, and panel parts carry their own codes (HB under CBC).
 */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { LAB_ORDER_ID, labOrder, labReport, labResults, labServer } from '../../test/lab';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const PATH = `/lab/orders/${LAB_ORDER_ID}`;
const BASE = `/api/v1/lab/orders/${LAB_ORDER_ID}`;
const FILE_ID = 'f0000000-0000-4000-8000-0000000000f7';
const R1 = 'a0000000-0000-4000-8000-000000000001';
const R2 = 'a0000000-0000-4000-8000-000000000002';

function cat(code: string, name: string, components: string[] = []): Schemas['CatalogueTestOut'] {
  return { id: `t-${code}`, code, name, components, is_panel: components.length > 0, loinc_code: null, retired: false,
    specimen: 'WHOLE_BLOOD', family_rule: 'ALLOWED' };
}
const CATALOGUE = [cat('CBC', 'Complete blood count', ['HB', 'WBC']), cat('HB', 'Haemoglobin'), cat('WBC', 'White cells'),
  cat('HBA1C', 'HbA1c'), cat('K', 'Potassium')];

function setup(over: Record<string, Handler> = {}, opts: { order?: Schemas['LabOrderOut']; results?: Schemas['ResultsOut'];
  profile?: Partial<Schemas['MemberProfileOut']> } = {}) {
  const order = opts.order ?? labOrder({ status: 'SAMPLE_COLLECTED',
    tests: [{ code: 'CBC', name: 'Complete blood count' }, { code: 'K', name: 'Potassium' }], tests_pending: ['CBC', 'K'] });
  return labServer({
    [`GET ${BASE}`]: () => json(200, order),
    [`GET ${BASE}/results`]: () => json(200, opts.results ?? labResults({ status: order.status, tests_pending: order.tests_pending })),
    [`GET ${BASE}/seq`]: () => json(200, { event_seq: 4 } satisfies Schemas['LabOrderSeq']),
    'GET /api/v1/catalogue/tests': () => json(200, { items: CATALOGUE, total: CATALOGUE.length } satisfies Schemas['CataloguePage']),
    [`POST ${BASE}/report-files`]: () => json(201, { file_id: FILE_ID, size_bytes: 2048, sha256: 'ab' } satisfies Schemas['FileUploaded']),
    [`POST ${BASE}/reports`]: () => json(201, labReport({ id: 'a0000000-0000-4000-8000-0000000000a9' })),
    ...over,
  }, { ...(opts.profile ? { profile: opts.profile } : {}) });
}

function pdf(name = 'report.pdf'): File {
  const f = new File(['%PDF-1.7'], name, { type: 'application/pdf' });
  Object.defineProperty(f, 'size', { value: 2048 });
  return f;
}

async function uploaded(user: ReturnType<typeof userEvent.setup>, box: HTMLElement, name = 'report.pdf') {
  await user.upload(within(box).getByLabelText('Report PDF'), pdf(name));
  await user.click(within(box).getByRole('button', { name: 'Upload the PDF' }));
  await within(box).findByText(new RegExp(`Uploaded: ${name}`));
}

async function potassium(user: ReturnType<typeof userEvent.setup>, box: HTMLElement, flag = '') {
  await user.click(within(box).getByRole('checkbox', { name: /Potassium/ }));
  await user.click(within(box).getByRole('button', { name: 'Add a value' }));
  const value = within(box).getByRole('group', { name: 'Value 1' });
  await user.selectOptions(within(value).getByRole('combobox', { name: /^Test/ }), 'K');
  await user.type(within(value).getByLabelText(/Number, exactly as printed/), '7.2');
  await user.type(within(value).getByLabelText(/^Unit/), 'mmol/L');
  await user.type(within(value).getByLabelText(/Range from/), '3.5');
  await user.type(within(value).getByLabelText(/Range to/), '5.0');
  if (flag) await user.selectOptions(within(value).getByRole('combobox', { name: /flag/ }), flag);
  return value;
}

describe('the report form (round 2)', () => {
  test('typed_value_outside_typed_range_without_flag_asks_first', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    await uploaded(user, box);
    await potassium(user, box);
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent("Potassium: 7.2 is above the range you typed (3.5–5.0). Choose the lab's flag, or send without one.");
    expect(server.called(`POST ${BASE}/reports`)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Send without a flag' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
    // never a flag derived on the client
    const body = server.called(`POST ${BASE}/reports`)[0]!.body as { values: Array<Record<string, unknown>> };
    expect(body.values[0]).not.toHaveProperty('flag');
  });

  test('a_value_with_the_labs_flag_or_inside_the_range_is_not_asked_about', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    await uploaded(user, box);
    await potassium(user, box, 'CRITICAL_HIGH');
    // Web review r3 (AA-2 (c)): a critical flag needs the critical tick (else the form refuses, naming the value).
    await user.click(within(box).getByRole('checkbox', { name: /holds a CRITICAL result/ }));
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  test('enter_in_a_value_field_never_sends_the_report', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    await uploaded(user, box);
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    const value = await potassium(user, box, 'HIGH');
    await user.type(within(value).getByLabelText(/^Unit/), '{Enter}');
    await user.type(within(value).getByLabelText(/Number, exactly as printed/), '{Enter}');
    await new Promise((r) => { setTimeout(r, 50); });
    expect(server.called(`POST ${BASE}/reports`)).toHaveLength(0);
  });

  test('replacing_the_pdf_clears_the_identity_tick', async () => {
    const user = userEvent.setup();
    setup();
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    await uploaded(user, box);
    const tick = within(box).getByRole('checkbox', { name: /This report is for/ });
    await user.click(tick);
    expect(tick).toBeChecked();
    await user.click(within(box).getByRole('button', { name: 'Choose a different file' }));
    expect(within(box).getByRole('checkbox', { name: /This report is for/ })).not.toBeChecked();
  });

  test('unticking_a_test_clears_its_values_test', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    await uploaded(user, box);
    await user.click(within(box).getByRole('checkbox', { name: /Complete blood count/ }));
    await user.click(within(box).getByRole('button', { name: 'Add a value' }));
    const value = within(box).getByRole('group', { name: 'Value 1' });
    await user.selectOptions(within(value).getByRole('combobox', { name: /^Test/ }), 'HB');
    await user.type(within(value).getByLabelText(/Number, exactly as printed/), '13.5');
    await user.click(within(box).getByRole('checkbox', { name: /Complete blood count/ }));   // untick CBC
    await user.click(within(box).getByRole('checkbox', { name: /Potassium/ }));
    expect(within(value).getByRole('combobox', { name: /^Test/ })).toHaveValue('');
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    expect(within(value).getByText('Choose the test.')).toBeInTheDocument();      // never a hidden HB sent with K
    expect(server.called(`POST ${BASE}/reports`)).toHaveLength(0);
  });

  test('report_sends_interpreter_and_conclusion', async () => {
    const user = userEvent.setup();
    const server = setup({}, { profile: { hfr_id: 'IN2910000123' } });
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    expect(within(box).getByLabelText(/Conclusion/)).toHaveAccessibleDescription(/never the patient's page/);
    await uploaded(user, box);
    await user.click(within(box).getByRole('checkbox', { name: /Potassium/ }));
    await user.type(within(box).getByLabelText(/Signed by/), 'Dr. Kavya Menon');
    await user.type(within(box).getByLabelText(/Their registration number/), 'KMC-12345');
    await user.type(within(box).getByLabelText(/Conclusion/), 'Hyperkalaemia.');
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
    expect(server.called(`POST ${BASE}/reports`)[0]!.body).toMatchObject({
      interpreter: { name: 'Dr. Kavya Menon', registration_number: 'KMC-12345' }, conclusion: 'Hyperkalaemia.' });
  });

  test('interpreter_required_refusal_lands_on_the_pathologist_fields', async () => {
    const user = userEvent.setup();
    setup({ [`POST ${BASE}/reports`]: () => refusal(422, 'INTERPRETER_REQUIRED', 'Send the signing pathologist (interpreter) '
      + 'and a short conclusion with this report: a single-test report reaches ABHA as a structured record', 'interpreter') });
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    expect(within(box).queryByLabelText(/Signed by/)).toBeNull();     // no HFR id: not shown until asked
    await uploaded(user, box);
    await user.click(within(box).getByRole('checkbox', { name: /Potassium/ }));
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    const name = await within(box).findByLabelText(/Signed by/);
    await waitFor(() => expect(name).toHaveFocus());
    expect(name).toHaveAccessibleDescription(/Send the signing pathologist/);
  });
});

describe('the correction form (Z-6)', () => {
  const v1 = labReport({ id: R1, version: 1, tests: ['K'], critical: true, critical_ticked: true,
    values: [{ test_code: 'K', analyte: null, loinc_code: null, value_quantity: '7.2', comparator: null, value_text: null,
      unit: 'mmol/L', reference_low: '3.5', reference_high: '5.0', reference_text: null, flag: 'CRITICAL_HIGH',
      interpretation: 'HH', comment: 'Repeated' }] });
  const order = labOrder({ status: 'REPORT_READY', tests: [{ code: 'K', name: 'Potassium' }], tests_reported: ['K'],
    tests_pending: [] });

  async function openCorrection(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole('button', { name: 'Correct report version 1' }));
    return screen.findByRole('form', { name: 'Correct report version 1' });
  }

  test('correction_offers_the_earlier_values', async () => {
    const user = userEvent.setup();
    const server = setup({ [`POST ${BASE}/reports/${R1}/correction`]: () => json(201, labReport({ id: R2, version: 2 })) },
      { order, results: labResults({ status: 'REPORT_READY', tests_reported: ['K'], tests_pending: [], reports: [v1] }) });
    renderAt(PATH);
    const box = await openCorrection(user);
    const value = within(box).getByRole('group', { name: 'Value 1' });
    expect(within(value).getByLabelText(/Number, exactly as printed/)).toHaveValue('7.2');
    expect(within(value).getByRole('combobox', { name: /^Test/ })).toHaveValue('K');
    await user.clear(within(value).getByLabelText(/^Unit/));
    await user.type(within(value).getByLabelText(/^Unit/), 'mEq/L');
    await uploaded(user, box, 'fixed.pdf');
    await user.selectOptions(within(box).getByRole('combobox', { name: /Why is it corrected/ }), 'VALUE_ERROR');
    await user.click(within(box).getByRole('radio', { name: /Yes — it holds a critical result/ }));
    await user.click(within(box).getByRole('button', { name: 'Send the correction' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Yes, send the correction' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports/${R1}/correction`)).toHaveLength(1));
    const body = server.called(`POST ${BASE}/reports/${R1}/correction`)[0]!.body as Schemas['CorrectionIn'];
    // kills: a correction that sends no values (the current version loses them)
    expect(body.values).toEqual([{ test_code: 'K', value_quantity: '7.2', unit: 'mEq/L', reference_low: '3.5',
      reference_high: '5.0', flag: 'CRITICAL_HIGH', comment: 'Repeated' }]);
    expect(body.critical).toBe(true);
  });

  test('correction_asks_critical_yes_or_no_without_default', async () => {
    const user = userEvent.setup();
    const server = setup({}, { order, results: labResults({ status: 'REPORT_READY', tests_reported: ['K'], tests_pending: [],
      reports: [v1] }) });
    renderAt(PATH);
    const box = await openCorrection(user);
    expect(within(box).getByText('Report version 1 — the version you are correcting — was marked critical.')).toBeInTheDocument();
    const yes = within(box).getByRole('radio', { name: /Yes — it holds a critical result/ });
    const no = within(box).getByRole('radio', { name: /No critical result/ });
    expect(yes).not.toBeChecked();
    expect(no).not.toBeChecked();
    await uploaded(user, box, 'fixed.pdf');
    await user.selectOptions(within(box).getByRole('combobox', { name: /Why is it corrected/ }), 'VALUE_ERROR');
    await user.click(within(box).getByRole('button', { name: 'Send the correction' }));
    expect(within(box).getByText('Answer whether the corrected report holds a critical result.')).toBeInTheDocument();
    expect(server.called(`POST ${BASE}/reports/${R1}/correction`)).toHaveLength(0);
  });

  test('a_second_correction_press_after_a_refusal_is_a_new_intent_but_a_retry_after_a_lost_answer_is_not', async () => {
    // API2-15: only the report form pinned key reuse; the correction's key per intent was untested.
    const user = userEvent.setup();
    let n = 0;
    const server = setup({ [`POST ${BASE}/reports/${R1}/correction`]: () => {
      n += 1;
      return n === 1 ? json(503, { detail: { code: 'UNAVAILABLE', message: 'x', field: null } })
        : json(201, labReport({ id: R2, version: 2 }));
    } }, { order, results: labResults({ status: 'REPORT_READY', tests_reported: ['K'], tests_pending: [], reports: [v1] }) });
    renderAt(PATH);
    const box = await openCorrection(user);
    await uploaded(user, box, 'fixed.pdf');
    await user.selectOptions(within(box).getByRole('combobox', { name: /Why is it corrected/ }), 'VALUE_ERROR');
    // Web review r3 (AA-2 (c)): v1's value is flagged critical high — "No" would be refused, so the answer is Yes.
    await user.click(within(box).getByRole('radio', { name: /Yes — it holds a critical result/ }));
    await user.click(within(box).getByRole('button', { name: 'Send the correction' }));
    // Web review r3 (AA-4): sent from the confirmation, whose error stays inside it for a retry.
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Yes, send the correction' }));
    expect(await within(dialog).findByRole('alert')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Yes, send the correction' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports/${R1}/correction`)).toHaveLength(2));
    const [a, b] = server.called(`POST ${BASE}/reports/${R1}/correction`);
    expect(b!.headers.get('Idempotency-Key')).toBe(a!.headers.get('Idempotency-Key'));
  });
});

describe('Z-2: the lab sees, next to the PDF, which printed values were withdrawn or corrected', () => {
  test('lab_cumulative_report_warns_next_to_its_pdf_by_the_tests_name', async () => {
    // API shape: v2 (cumulative) repeats K — so it carries NO K value — and K's holder v1 was withdrawn.
    const v2 = labReport({ id: R2, version: 2, tests: ['K', 'CBC'], repeated_tests: ['K'],
      values: [{ test_code: 'HB', analyte: null, loinc_code: null, value_quantity: '13.5', comparator: null, value_text: null,
        unit: 'g/dL', reference_low: '12.0', reference_high: '15.5', reference_text: null, flag: 'NORMAL', interpretation: 'N',
        comment: null }],
      corrected_later: [{ test: 'K', change: 'WITHDRAWN', corrected_on: null, correction_report_id: null }] });
    setup({}, { order: labOrder({ status: 'REPORT_READY', tests: [{ code: 'K', name: 'Potassium' }, { code: 'CBC', name: 'Complete blood count' }],
      tests_reported: ['CBC'], tests_pending: ['K'] }),
    results: labResults({ status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['K'], reports: [v2] }) });
    renderAt(PATH);
    const report = await screen.findByTestId('report-2');
    // UX2-12: a null date is worded without a date
    const warning = within(report).getByText('This PDF also prints Potassium, which was withdrawn — ignore that value in the PDF.');
    const pdfButton = within(report).getByRole('button', { name: 'Get the report PDF' });
    expect(warning.compareDocumentPosition(pdfButton) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(report).not.toHaveTextContent(/withdrawn on\s+—/);
  });
});
