import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { LabOrderSeq } from '../../api/b7-types';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { LAB_ORDER_ID, labOrder, labReport, labResults, labServer } from '../../test/lab';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const PATH = `/lab/orders/${LAB_ORDER_ID}`;
const BASE = `/api/v1/lab/orders/${LAB_ORDER_ID}`;
const FILE_ID = 'f0000000-0000-4000-8000-0000000000f7';

function cat(code: string, name: string, components: string[] = []): Schemas['CatalogueTestOut'] {
  return { id: `t-${code}`, code, name, components, is_panel: components.length > 0, loinc_code: null, retired: false,
    specimen: 'WHOLE_BLOOD', family_rule: 'ALLOWED' };
}
const CATALOGUE = [cat('CBC', 'Complete blood count', ['HB', 'WBC']), cat('HB', 'Haemoglobin'), cat('WBC', 'White cells'),
  cat('HBA1C', 'HbA1c')];

function setup(over: Record<string, Handler> = {}, opts: { profile?: Partial<Schemas['MemberProfileOut']>;
  order?: ReturnType<typeof labOrder> } = {}) {
  const order = opts.order ?? labOrder({ status: 'SAMPLE_COLLECTED' });
  return labServer({
    [`GET ${BASE}`]: () => json(200, order),
    [`GET ${BASE}/results`]: () => json(200, labResults({ status: order.status, tests_pending: order.tests_pending,
      tests_reported: order.tests_reported })),
    [`GET ${BASE}/seq`]: () => json(200, { event_seq: 4 } satisfies LabOrderSeq),
    'GET /api/v1/catalogue/tests': () => json(200, { items: CATALOGUE, total: CATALOGUE.length } satisfies Schemas['CataloguePage']),
    [`POST ${BASE}/report-files`]: () => json(201, { file_id: FILE_ID, size_bytes: 2048, sha256: 'ab' } satisfies Schemas['FileUploaded']),
    [`POST ${BASE}/reports`]: () => json(201, labReport({ id: 'a0000000-0000-4000-8000-0000000000a9' })),
    ...over,
  }, { ...(opts.profile ? { profile: opts.profile } : {}) });
}

function file(name = 'report.pdf', type = 'application/pdf', size = 2048): File {
  const f = new File(['%PDF-1.7'], name, { type });
  Object.defineProperty(f, 'size', { value: size });
  return f;
}

async function form() {
  return screen.findByRole('form', { name: 'Send a report' });
}

async function upload(user: ReturnType<typeof userEvent.setup>, f = file()) {
  const box = await form();
  await user.upload(within(box).getByLabelText('Report PDF'), f);
  await user.click(within(box).getByRole('button', { name: 'Upload the PDF' }));
  await within(box).findByText(/Uploaded: /);
  return box;
}

describe('the lab report form', () => {
  test('refuses_a_non_pdf_before_uploading', async () => {
    const user = userEvent.setup({ applyAccept: false });
    const server = setup();
    renderAt(PATH);
    const box = await form();
    await user.upload(within(box).getByLabelText('Report PDF'), file('scan.jpg', 'image/jpeg'));
    expect(within(box).getByText(/This file is not a PDF/)).toBeInTheDocument();
    expect(within(box).getByRole('button', { name: 'Upload the PDF' })).toBeDisabled();
    expect(server.called(`POST ${BASE}/report-files`)).toHaveLength(0);
  });

  test('refuses_over_20_mib_before_uploading', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt(PATH);
    const box = await form();
    await user.upload(within(box).getByLabelText('Report PDF'), file('big.pdf', 'application/pdf', 20 * 1024 * 1024 + 1));
    expect(within(box).getByText(/This file is 20.0 MB; the most allowed is 20 MB/)).toBeInTheDocument();
    expect(server.called(`POST ${BASE}/report-files`)).toHaveLength(0);
  });

  test('server_413_shows_its_size_message', async () => {
    const user = userEvent.setup();
    setup({ [`POST ${BASE}/report-files`]: () => refusal(413, 'REPORT_TOO_LARGE', 'The report file is too large (server limit 15 MB)') });
    renderAt(PATH);
    const box = await form();
    await user.upload(within(box).getByLabelText('Report PDF'), file());
    await user.click(within(box).getByRole('button', { name: 'Upload the PDF' }));
    // kills: a generic error for the server's own limit
    expect(await within(box).findByText('The report file is too large (server limit 15 MB)')).toBeInTheDocument();
  });

  test('upload_sends_the_raw_file_as_application_pdf', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt(PATH);
    const f = file();
    await upload(user, f);
    const call = server.called(`POST ${BASE}/report-files`)[0]!;
    expect(call.headers.get('Content-Type')).toBe('application/pdf');
    expect(call.body).toBe(f);
  });

  test('upload_button_disabled_while_uploading', async () => {
    const user = userEvent.setup();
    let release: () => void = () => undefined;
    const server = setup({ [`POST ${BASE}/report-files`]: () => new Promise<Response>((ok) => {
      release = () => ok(json(201, { file_id: FILE_ID, size_bytes: 2048, sha256: 'ab' } satisfies Schemas['FileUploaded']));
    }) });
    renderAt(PATH);
    const box = await form();
    await user.upload(within(box).getByLabelText('Report PDF'), file());
    const button = within(box).getByRole('button', { name: 'Upload the PDF' });
    await user.click(button);
    expect(within(box).getByRole('button', { name: 'Uploading…' })).toBeDisabled();
    await user.click(within(box).getByRole('button', { name: 'Uploading…' }));
    expect(server.called(`POST ${BASE}/report-files`)).toHaveLength(1);
    release();
    expect(await within(box).findByText(/Uploaded: report.pdf/)).toBeInTheDocument();
  });

  test('attach_needs_the_patient_confirmation', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt(PATH);
    const box = await upload(user);
    await user.click(within(box).getByRole('checkbox', { name: /Complete blood count/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    // kills: attaching without the positive identification step (W-7)
    expect(within(box).getByText("Tick the box to confirm the report is this patient's.")).toBeInTheDocument();
    expect(server.called(`POST ${BASE}/reports`)).toHaveLength(0);
    const confirm = within(box).getByRole('checkbox', { name: /This report is for Meera Iyer, 41 years, female, order ABCD-1234/ });
    await user.click(confirm);
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
    const call = server.called(`POST ${BASE}/reports`)[0]!;
    expect(call.body).toEqual({ file_id: FILE_ID, tests: ['CBC'], values: [], critical: false });
    expect(call.headers.get('Idempotency-Key')).toMatch(/^[0-9a-f-]{36}$/);
  });

  test('double_click_attaches_one_report', async () => {
    const user = userEvent.setup();
    let release: () => void = () => undefined;
    const server = setup({ [`POST ${BASE}/reports`]: () => new Promise<Response>((ok) => {
      release = () => ok(json(201, labReport()));
    }) });
    renderAt(PATH);
    const box = await upload(user);
    await user.click(within(box).getByRole('checkbox', { name: /Complete blood count/ }));
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    const send = within(box).getByRole('button', { name: 'Attach the report to this order' });
    await user.dblClick(send);
    await user.click(send);
    expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1);
    release();
    expect(await screen.findByText('Report version 1 was sent.')).toBeInTheDocument();
  });

  test('a_retried_attach_after_a_lost_answer_reuses_the_idempotency_key', async () => {
    const user = userEvent.setup();
    let n = 0;
    const server = setup({ [`POST ${BASE}/reports`]: () => {
      n += 1;
      return n === 1 ? json(503, { detail: { code: 'UNAVAILABLE', message: 'x', field: null } }) : json(201, labReport());
    } });
    renderAt(PATH);
    const box = await upload(user);
    await user.click(within(box).getByRole('checkbox', { name: /Complete blood count/ }));
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    expect(await within(box).findByRole('alert')).toBeInTheDocument();
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(2));
    const [a, b] = server.called(`POST ${BASE}/reports`);
    expect(b!.headers.get('Idempotency-Key')).toBe(a!.headers.get('Idempotency-Key'));   // one report, whatever happened
  });

  test('tests_reported_and_pending_shown_by_name', async () => {
    setup({}, { order: labOrder({ status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'] }) });
    renderAt(PATH);
    const box = await form();
    expect(within(box).getByText('Reported so far').nextElementSibling).toHaveTextContent('Complete blood count');
    expect(within(box).getByText('Still waiting for a result').nextElementSibling).toHaveTextContent('HbA1c');
    expect(within(box).queryByRole('checkbox', { name: /Complete blood count/ })).toBeNull();   // only pending tests
    expect(within(box).getByRole('checkbox', { name: /HbA1c/ })).toBeInTheDocument();
  });

  test('comment_box_says_it_reaches_the_doctor_never_the_patient', async () => {
    setup();
    renderAt(PATH);
    const box = await form();
    expect(within(box).getByLabelText(/Comment for the doctor/)).toHaveAccessibleDescription(/Reaches the doctor \(and your lab\), NEVER the patient/);
  });

  test('written_value_40_and_range_60_say_they_reach_the_patient', async () => {
    const user = userEvent.setup();
    setup();
    renderAt(PATH);
    const box = await form();
    await user.click(within(box).getByRole('button', { name: 'Add a value' }));
    await user.click(within(box).getByRole('radio', { name: 'written words' }));
    const text = within(box).getByLabelText(/Written result/);
    expect(text).toHaveAttribute('maxlength', '40');
    expect(text).toHaveAccessibleDescription(/THE PATIENT SEES THIS/);
    const range = within(box).getByLabelText(/Written range/);
    expect(range).toHaveAttribute('maxlength', '60');
    expect(range).toHaveAccessibleDescription(/THE PATIENT SEES THIS/);
  });

  test('critical_tick_explained', async () => {
    setup();
    renderAt(PATH);
    const box = await form();
    expect(within(box).getByRole('checkbox', { name: 'This report holds a CRITICAL result' }))
      .toHaveAccessibleDescription(/ordering doctor is texted at once.*within 30 minutes.*admins/);
  });

  test('quantity_is_sent_as_typed_and_flag_select_has_words', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt(PATH);
    const box = await upload(user);
    await user.click(within(box).getByRole('checkbox', { name: /Complete blood count/ }));
    await user.click(within(box).getByRole('button', { name: 'Add a value' }));
    const value = within(box).getByRole('group', { name: 'Value 1' });
    // a panel's components are offered by name
    await user.selectOptions(within(value).getByRole('combobox', { name: /^Test/ }), 'HB');
    await user.type(within(value).getByLabelText(/Number, exactly as printed/), '13.50');
    await user.type(within(value).getByLabelText(/^Unit/), 'g/dL');
    await user.type(within(value).getByLabelText(/Range from/), '12.0');
    await user.type(within(value).getByLabelText(/Range to/), '15.5');
    const flag = within(value).getByRole('combobox', { name: /flag/ });
    expect(within(flag).getByRole('option', { name: 'Critical high' })).toBeInTheDocument();
    expect(within(flag).queryByRole('option', { name: 'CRITICAL_HIGH' })).toBeNull();
    await user.selectOptions(flag, 'NORMAL');
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
    const body = server.called(`POST ${BASE}/reports`)[0]!.body as { values: Array<Record<string, unknown>> };
    // kills: Number('13.50') → 13.5 (Quantity is a Decimal: the typed string is the value)
    expect(body.values).toEqual([{ test_code: 'HB', value_quantity: '13.50', unit: 'g/dL', reference_low: '12.0',
      reference_high: '15.5', flag: 'NORMAL' }]);
  });

  test('a_bad_number_is_refused_on_its_field', async () => {
    const user = userEvent.setup();
    const server = setup();
    renderAt(PATH);
    const box = await upload(user);
    await user.click(within(box).getByRole('checkbox', { name: /Complete blood count/ }));
    await user.click(within(box).getByRole('button', { name: 'Add a value' }));
    const value = within(box).getByRole('group', { name: 'Value 1' });
    await user.selectOptions(within(value).getByRole('combobox', { name: /^Test/ }), 'HB');
    await user.type(within(value).getByLabelText(/Number, exactly as printed/), '13,5');
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    expect(within(value).getByText(/Write the number with digits/)).toBeInTheDocument();
    expect(server.called(`POST ${BASE}/reports`)).toHaveLength(0);
  });

  test('value_differs_409_names_the_test', async () => {
    const user = userEvent.setup();
    setup({ [`POST ${BASE}/reports`]: () => refusal(409, 'VALUE_DIFFERS',
      'HB differs from report v1. A repeated test must match report v1 exactly; to change a reported result, send a correction of report v1.', 'values') });
    renderAt(PATH);
    const box = await upload(user);
    await user.click(within(box).getByRole('checkbox', { name: /Complete blood count/ }));
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    expect(await within(box).findByText(/HB differs from report v1/)).toBeInTheDocument();
  });

  test('values_optional_on_the_web_page', async () => {
    setup();
    renderAt(PATH);
    const box = await form();
    expect(within(box).getByText(/Typing the values is optional on this page/)).toBeInTheDocument();
    expect(within(box).queryByRole('group', { name: 'Value 1' })).toBeNull();
  });

  test('suspended_lab_still_reports_an_accepted_order', async () => {
    const user = userEvent.setup();
    const server = setup({}, { profile: { suspended: true, suspension_reason: 'NON_PAYMENT' } });
    renderAt(PATH);
    expect(await screen.findByText(/Your membership is suspended/)).toBeInTheDocument();
    // R-01: kills hiding the form for suspended members
    const box = await upload(user);
    await user.click(within(box).getByRole('checkbox', { name: /Complete blood count/ }));
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
  });

  test('no_form_before_the_sample_or_when_nothing_is_pending', async () => {
    setup({}, { order: labOrder({ status: 'ACCEPTED' }) });
    const first = renderAt(PATH);
    await screen.findByRole('button', { name: 'Sample collected' });
    expect(screen.queryByRole('form', { name: 'Send a report' })).toBeNull();
    first.unmount();
    vi.unstubAllGlobals();
    setup({}, { order: labOrder({ status: 'COMPLETED', tests_reported: ['CBC', 'HBA1C'], tests_pending: [] }) });
    renderAt(PATH);
    await screen.findByTestId('lab-order-header');
    expect(screen.queryByRole('form', { name: 'Send a report' })).toBeNull();
  });

  test('report_form_is_axe_clean', async () => {
    const user = userEvent.setup();
    setup();
    renderAt(PATH);
    const box = await form();
    await user.click(within(box).getByRole('button', { name: 'Add a value' }));
    await expectNoAxeViolations(document.body);
  });
});
