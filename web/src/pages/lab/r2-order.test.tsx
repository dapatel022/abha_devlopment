/**
 * Web review round 2 — the lab's order page (rulings Z-3, Z-5, Z-12, Z-14; UX2-3, UX2-5, UX2-7, UX2-10, UX2-13,
 * UX2-17, API2-6, API2-14, API2-17). Every re-read in these tests answers LATE (a real delay, DONT-DO #132): an
 * instant fake hides a page that unmounts what the person typed or was told.
 */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { criticalAlert, LAB_ORDER_ID, labOrder, labReport, labResults, labServer } from '../../test/lab';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const PATH = `/lab/orders/${LAB_ORDER_ID}`;
const BASE = `/api/v1/lab/orders/${LAB_ORDER_ID}`;
const FILE_ID = 'f0000000-0000-4000-8000-0000000000f7';
const DELAY = 60;

/** An answer that arrives after a real delay. */
function late(r: () => Response, ms = DELAY): Promise<Response> {
  return new Promise((ok) => { setTimeout(() => ok(r()), ms); });
}

function cat(code: string, name: string, components: string[] = []): Schemas['CatalogueTestOut'] {
  return { id: `t-${code}`, code, name, components, is_panel: components.length > 0, loinc_code: null, retired: false,
    specimen: 'WHOLE_BLOOD', family_rule: 'ALLOWED' };
}
const CATALOGUE = [cat('CBC', 'Complete blood count', ['HB', 'WBC']), cat('HB', 'Haemoglobin'), cat('WBC', 'White cells'),
  cat('HBA1C', 'HbA1c')];

/** Reads answer late from the SECOND read on (the first read is the page opening). */
function setup(orders: () => Schemas['LabOrderOut'], over: Record<string, Handler> = {},
  results: () => Schemas['ResultsOut'] = () => labResults({ status: orders().status, tests_pending: orders().tests_pending })) {
  let reads = 0;
  return labServer({
    [`GET ${BASE}`]: () => { reads += 1; return reads === 1 ? json(200, orders()) : late(() => json(200, orders())); },
    [`GET ${BASE}/results`]: () => late(() => json(200, results()), 10),
    [`GET ${BASE}/seq`]: () => json(200, { event_seq: 4 } satisfies Schemas['LabOrderSeq']),
    'GET /api/v1/catalogue/tests': () => json(200, { items: CATALOGUE, total: CATALOGUE.length } satisfies Schemas['CataloguePage']),
    [`POST ${BASE}/report-files`]: () => json(201, { file_id: FILE_ID, size_bytes: 2048, sha256: 'ab' } satisfies Schemas['FileUploaded']),
    ...over,
  });
}

function pdf(): File {
  const f = new File(['%PDF-1.7'], 'report.pdf', { type: 'application/pdf' });
  Object.defineProperty(f, 'size', { value: 2048 });
  return f;
}

async function typeADraft(user: ReturnType<typeof userEvent.setup>) {
  const box = await screen.findByRole('form', { name: 'Send a report' });
  await user.upload(within(box).getByLabelText('Report PDF'), pdf());
  await user.click(within(box).getByRole('button', { name: 'Upload the PDF' }));
  await within(box).findByText(/Uploaded: report.pdf/);
  await user.click(within(box).getByRole('checkbox', { name: /Complete blood count/ }));
  await user.type(within(box).getByLabelText(/Comment for the doctor/), 'Haemolysed sample, value repeated twice');
  return box;
}

async function expectDraftKept() {
  const box = await screen.findByRole('form', { name: 'Send a report' });
  expect(within(box).getByLabelText(/Comment for the doctor/)).toHaveValue('Haemolysed sample, value repeated twice');
  expect(within(box).getByRole('checkbox', { name: /Complete blood count/ })).toBeChecked();
  expect(within(box).getByText(/Uploaded: report.pdf/)).toBeInTheDocument();
}

describe('Z-3: a re-read never wipes what the lab person typed or was told', () => {
  test('typed_report_survives_an_action_on_the_same_page', async () => {
    const user = userEvent.setup();
    let status: Schemas['OrderStatus'] = 'SAMPLE_COLLECTED';
    const server = setup(() => labOrder({ status }), {
      [`POST ${BASE}/in-testing`]: () => { status = 'IN_TESTING'; return json(200, labOrder({ status })); },
    });
    renderAt(PATH);
    await typeADraft(user);
    await user.click(screen.getByRole('button', { name: 'In testing' }));
    await waitFor(() => expect(server.called(`GET ${BASE}`).length).toBe(2));
    await screen.findByText('In testing', { selector: '.badge *, .badge' });
    await expectDraftKept();
  });

  test('typed_report_survives_marking_a_test_not_performed', async () => {
    const user = userEvent.setup();
    let pending = ['CBC', 'HBA1C'];
    setup(() => labOrder({ status: 'IN_TESTING', tests_pending: pending }), {
      [`POST ${BASE}/tests/HBA1C/not-performed`]: () => { pending = ['CBC']; return json(200, labOrder({ status: 'IN_TESTING', tests_pending: pending })); },
    }, () => labResults({ status: 'IN_TESTING', tests_pending: pending,
      tests_not_performed: pending.length === 1 ? [{ code: 'HBA1C', reason: 'SAMPLE_UNSUITABLE', note: null,
        at: '2026-12-03T06:00:00Z' }] : [] }));
    renderAt(PATH);
    await typeADraft(user);
    await user.click(screen.getByRole('button', { name: 'Mark HbA1c as not performed' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getAllByRole('radio')[0]!);
    await user.click(within(dialog).getByRole('button', { name: 'Mark it not performed' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await expectDraftKept();
  });

  test('typed_report_survives_reload_from_the_changed_banner', async () => {
    const user = userEvent.setup();
    let seq = 4;
    setup(() => labOrder({ status: 'SAMPLE_COLLECTED' }), {
      [`GET ${BASE}/seq`]: () => json(200, { event_seq: seq } satisfies Schemas['LabOrderSeq']),
    });
    renderAt(PATH);
    await typeADraft(user);
    seq = 5;
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    document.dispatchEvent(new Event('visibilitychange'));
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
    document.dispatchEvent(new Event('visibilitychange'));
    const banner = (await screen.findByText(/^This order changed since/)).closest('.changed-banner') as HTMLElement;
    // kills: the reload button without the reassurance while a report is being typed
    expect(within(banner).getByText('Your typed report is kept.')).toBeInTheDocument();
    await user.click(within(banner).getByRole('button', { name: 'Reload the order' }));
    await expectDraftKept();
  });

  test('a_409_on_attach_keeps_the_draft_and_says_why', async () => {
    const user = userEvent.setup();
    const server = setup(() => labOrder({ status: 'SAMPLE_COLLECTED' }), {
      [`POST ${BASE}/reports`]: () => refusal(409, 'ORDER_STATE_CONFLICT', 'The order is not in a state that takes a report'),
    });
    renderAt(PATH);
    const box = await typeADraft(user);
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    // kills: ReportForm's 409 not re-reading the order (API2-14)
    await waitFor(() => expect(server.called(`GET ${BASE}`).length).toBe(2));
    await expectDraftKept();
    expect(await screen.findByText(/This order changed since you opened it/)).toBeInTheDocument();
    expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1);
  });

  test('the_draft_is_cleared_only_after_a_successful_send', async () => {
    const user = userEvent.setup();
    let reported = false;
    setup(() => (reported ? labOrder({ status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'] })
      : labOrder({ status: 'SAMPLE_COLLECTED' })), {
      [`POST ${BASE}/reports`]: () => { reported = true; return json(201, labReport()); },
    });
    renderAt(PATH);
    const box = await typeADraft(user);
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    expect(await screen.findByText('Report version 1 was sent.')).toBeInTheDocument();
    await waitFor(() => expect(within(screen.getByRole('form', { name: 'Send a report' }))
      .getByLabelText(/Comment for the doctor/)).toHaveValue(''));
  });

  test('lab_accept_409_reason_survives_the_reread', async () => {
    const user = userEvent.setup();
    const server = setup(() => labOrder({ status: 'SENT', patient: { ...labOrder().patient, phone: null } }), {
      [`POST ${BASE}/accept`]: () => refusal(409, 'ORDER_STATE_CONFLICT', 'Only an order not yet accepted can be accepted'),
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Accept the order' }));
    await waitFor(() => expect(server.called(`GET ${BASE}`).length).toBe(2));
    await new Promise((r) => { setTimeout(r, DELAY + 30); });
    const said = await screen.findByText('This order changed since you opened it. It was read again: check it and try again.');
    // the message gets focus (it is what the person must read next)
    await waitFor(() => expect(said.closest('[role="alert"]')).toHaveFocus());
  });

  test('a_correction_409_rereads_the_order', async () => {
    // API2-14: ReportActions' conflict re-read was untested (a mutant without onConflict survived).
    const user = userEvent.setup();
    const report = labReport({ tests: ['CBC'] });
    const server = setup(() => labOrder({ status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'] }), {
      [`POST ${BASE}/reports/${report.id}/withdraw`]: () => refusal(409, 'ORDER_STATE_CONFLICT', 'x'),
    }, () => labResults({ status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'], reports: [report] }));
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Withdraw report version 1' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getAllByRole('radio')[2]!);
    await user.click(within(dialog).getByRole('button', { name: 'Withdraw the report' }));
    await waitFor(() => expect(server.called(`GET ${BASE}`).length).toBe(2));
    expect(await within(dialog).findByText(/This order changed since you opened it/)).toBeInTheDocument();
  });

  test('a_seq_404_shows_the_changed_banner', async () => {
    // API2-14: the lab's changed banner when the order left the lab (the /seq answers 404 and the poll stops).
    setup(() => labOrder({ status: 'ACCEPTED' }), { [`GET ${BASE}/seq`]: () => refusal(404, 'ORDER_NOT_FOUND', 'gone') });
    renderAt(PATH);
    expect(await screen.findByText(/^This order changed since/)).toBeInTheDocument();
  });

  test('recollection_limit_refusal_is_said_in_our_words', async () => {
    const user = userEvent.setup();
    setup(() => labOrder({ status: 'IN_TESTING', recollections: 2 }), {
      [`POST ${BASE}/recollection-needed`]: () => refusal(409, 'RECOLLECTION_LIMIT_REACHED', 'RAW SERVER WORDS'),
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'A new sample is needed' }));
    const dialog = await screen.findByRole('dialog');
    await user.selectOptions(within(dialog).getByRole('combobox', { name: /Reason/ }), 'SAMPLE_HAEMOLYSED');
    await user.click(within(dialog).getByRole('button', { name: 'Ask for a new sample' }));
    expect(await within(dialog).findByText(/has had the most new samples allowed \(3\)/)).toBeInTheDocument();
    expect(screen.queryByText('RAW SERVER WORDS')).toBeNull();
  });
});

describe('Z-14: the lab confirms naming the patient, and reads the facts first', () => {
  test('sample_collected_asks_first_naming_the_patient', async () => {
    const user = userEvent.setup();
    const server = setup(() => labOrder({ status: 'ACCEPTED', fasting: 'NO', pregnancy: 'UNKNOWN' }), {
      [`POST ${BASE}/sample-collected`]: () => json(200, labOrder({ status: 'SAMPLE_COLLECTED' })),
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Sample collected' }));
    const dialog = await screen.findByRole('dialog');
    expect(server.called(`POST ${BASE}/sample-collected`)).toHaveLength(0);       // kills: one press records it
    expect(dialog).toHaveTextContent('Meera Iyer');
    expect(dialog).toHaveTextContent('ABCD-1234');
    expect(dialog).toHaveTextContent(/Fasting: No/);
    expect(dialog).toHaveTextContent(/Pregnant: Not known/);
    await user.click(within(dialog).getByRole('button', { name: 'Yes, the sample is collected' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/sample-collected`)).toHaveLength(1));
  });

  test('the_facts_come_before_the_actions', async () => {
    setup(() => labOrder({ status: 'ACCEPTED', fasting: 'YES' }));
    renderAt(PATH);
    const facts = await screen.findByTestId('lab-order-facts');
    const actions = screen.getByRole('heading', { name: 'What to do next' });
    // kills: the actions above the facts the collector must read first
    expect(facts.compareDocumentPosition(actions) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  test.each([
    ['SENT', 'Decline the order'], ['ACCEPTED', 'Give the order back'], ['IN_TESTING', 'A new sample is needed'],
  ] as const)('the_%s_dialog_names_the_patient_and_reference', async (status, button) => {
    const user = userEvent.setup();
    setup(() => labOrder({ status }));
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: button }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('Meera Iyer');
    expect(dialog).toHaveTextContent('ABCD-1234');
  });

  test('after_the_labs_own_decline_the_page_says_you_declined_it', async () => {
    // API2-17: the re-read 404 after the lab's own decline must not blame the patient.
    const user = userEvent.setup();
    let declined = false;
    setup(() => labOrder({ status: 'SENT' }), {
      [`GET ${BASE}`]: () => (declined ? late(() => refusal(404, 'ORDER_NOT_FOUND', 'gone')) : json(200, labOrder({ status: 'SENT' }))),
      [`POST ${BASE}/decline`]: () => { declined = true; return json(200, labOrder({ status: 'SENT' })); },
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Decline the order' }));
    const dialog = await screen.findByRole('dialog');
    await user.selectOptions(within(dialog).getByRole('combobox', { name: /Reason/ }), 'NO_CAPACITY');
    await user.click(within(dialog).getByRole('button', { name: 'Decline it' }));
    expect(await screen.findByText('You declined this order. It is no longer at your lab.')).toBeInTheDocument();
    expect(screen.queryByText(/the patient chose another lab/)).toBeNull();
  });

  test('after_the_labs_own_give_back_the_page_says_you_gave_it_back', async () => {
    const user = userEvent.setup();
    let released = false;
    setup(() => labOrder({ status: 'ACCEPTED' }), {
      [`GET ${BASE}`]: () => (released ? late(() => refusal(404, 'ORDER_NOT_FOUND', 'gone')) : json(200, labOrder({ status: 'ACCEPTED' }))),
      [`POST ${BASE}/release`]: () => { released = true; return json(200, labOrder({ status: 'ACCEPTED' })); },
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Give the order back' }));
    const dialog = await screen.findByRole('dialog');
    await user.selectOptions(within(dialog).getByRole('combobox', { name: /Reason/ }), 'NO_CAPACITY');
    await user.click(within(dialog).getByRole('button', { name: 'Give it back' }));
    expect(await screen.findByText('You gave this order back. It is no longer at your lab.')).toBeInTheDocument();
  });
});

describe('Z-5 / UX2-7 / UX2-13: the lab can act on a critical result', () => {
  test('open_critical_box_shows_the_clinic_phone_as_a_call_link', async () => {
    setup(() => labOrder({ status: 'REPORT_READY', critical_alert: criticalAlert(), clinic_phone: '+918012345678' }));
    renderAt(PATH);
    const box = await screen.findByTestId('lab-alert');
    // Web review r3 (AA-7): labelled as the clinic's registered contact number.
    const call = within(box).getByRole('link', { name: /Phone Sunrise Clinic — the clinic's registered contact number: \+91 80123 45678/ });
    expect(call).toHaveAttribute('href', 'tel:+918012345678');
  });

  test('open_critical_box_without_a_clinic_phone_says_where_to_find_it', async () => {
    setup(() => labOrder({ status: 'REPORT_READY', critical_alert: criticalAlert(), clinic_phone: null }));
    renderAt(PATH);
    const box = await screen.findByTestId('lab-alert');
    expect(within(box).queryByRole('link', { name: /^Phone/ })).toBeNull();
    expect(box).toHaveTextContent(/The network has no phone number for this clinic/);
  });

  test('no_doctor_critical_box_says_phone_the_patient_with_the_patients_number', async () => {
    setup(() => labOrder({ status: 'REPORT_READY', no_doctor: true, doctor: null, clinic: null, clinic_phone: null,
      ordered_through: { id: 'a1', name: 'Family Health' }, critical_alert: criticalAlert({ no_doctor: true }) }));
    renderAt(PATH);
    const box = await screen.findByTestId('lab-alert');
    expect(within(box).getByRole('link', { name: /Phone the patient: \+91 98123 00011/ })).toHaveAttribute('href', 'tel:+919812300011');
    expect(box).not.toHaveTextContent(/clinic/i);
  });

  test('the_patient_contacted_dialog_is_outside_the_alert_region', async () => {
    const user = userEvent.setup();
    setup(() => labOrder({ status: 'REPORT_READY', no_doctor: true, doctor: null, clinic: null,
      critical_alert: criticalAlert({ no_doctor: true }) }));
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Patient contacted' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog.closest('[role="alert"]')).toBeNull();
  });

  test('already_acknowledged_on_patient_contacted_is_not_an_error', async () => {
    // API2-15: 409 ALREADY_ACKNOWLEDGED means somebody recorded it first: re-read, no error.
    const user = userEvent.setup();
    let acked = false;
    const server = setup(() => labOrder({ status: 'REPORT_READY', no_doctor: true, doctor: null, clinic: null,
      critical_alert: acked ? criticalAlert({ no_doctor: true, acknowledged_at: '2026-12-03T06:10:00Z', acknowledged_role: 'APP_USER' })
        : criticalAlert({ no_doctor: true }) }), {
      [`POST ${BASE}/critical-alerts/patient-contacted`]: () => { acked = true; return refusal(409, 'ALREADY_ACKNOWLEDGED', 'RAW'); },
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Patient contacted' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Yes, we spoke to the patient' }));
    await waitFor(() => expect(server.called(`GET ${BASE}`).length).toBe(2));
    expect(await screen.findByText(/Acknowledged by the family app at/)).toBeInTheDocument();
    expect(screen.queryByText('RAW')).toBeNull();
  });
});

describe('Z-12: a test marked not performed can still be reported', () => {
  test('not_performed_test_can_be_reported_and_clears_the_mark', async () => {
    const user = userEvent.setup();
    const order = labOrder({ status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: [],
      tests_not_performed: [{ code: 'HBA1C', reason: 'SAMPLE_UNSUITABLE', note: null, at: '2026-12-03T06:00:00Z' }] });
    const server = setup(() => order, { [`POST ${BASE}/reports`]: () => json(201, labReport({ tests: ['HBA1C'] })) });
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    expect(within(box).getByText('Tests marked not performed (a report clears the mark)')).toBeInTheDocument();
    await user.upload(within(box).getByLabelText('Report PDF'), pdf());
    await user.click(within(box).getByRole('button', { name: 'Upload the PDF' }));
    await within(box).findByText(/Uploaded: report.pdf/);
    await user.click(within(box).getByRole('checkbox', { name: /HbA1c/ }));
    await user.click(within(box).getByRole('checkbox', { name: /This report is for/ }));
    await user.click(within(box).getByRole('button', { name: 'Attach the report to this order' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/reports`)).toHaveLength(1));
    expect((server.called(`POST ${BASE}/reports`)[0]!.body as { tests: string[] }).tests).toEqual(['HBA1C']);
  });

  test('completed_order_with_not_performed_test_offers_the_form', async () => {
    setup(() => labOrder({ status: 'COMPLETED', tests_reported: ['CBC'], tests_pending: [],
      tests_not_performed: [{ code: 'HBA1C', reason: 'SAMPLE_UNSUITABLE', note: null, at: '2026-12-03T06:00:00Z' }] }));
    renderAt(PATH);
    const box = await screen.findByRole('form', { name: 'Send a report' });
    expect(within(box).getByRole('checkbox', { name: /HbA1c/ })).toBeInTheDocument();
    expect(within(box).queryByRole('checkbox', { name: /Complete blood count/ })).toBeNull();   // reported: correct it instead
  });

  test('the_not_performed_dialog_says_a_later_report_clears_it', async () => {
    const user = userEvent.setup();
    setup(() => labOrder({ status: 'IN_TESTING' }));
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Mark HbA1c as not performed' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent(/If the test is done later \(for example on a new sample\), send its report: the report clears this mark\./);
  });
});
