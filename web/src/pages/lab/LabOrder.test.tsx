import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { LAB_ORDER_ID, labOrder, labResults, labServer } from '../../test/lab';
import { renderAt } from '../../test/render';
import { json, refusal, type Handler } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const PATH = `/lab/orders/${LAB_ORDER_ID}`;
const BASE = `/api/v1/lab/orders/${LAB_ORDER_ID}`;

function setup(order: Schemas['LabOrderOut'] = labOrder({ status: 'SENT', patient: { ...labOrder().patient, phone: null } }),
  over: Record<string, Handler> = {}, opts: { staff?: boolean } = {}) {
  return labServer({
    [`GET ${BASE}`]: () => json(200, order),
    [`GET ${BASE}/results`]: () => json(200, labResults({ status: order.status })),
    [`GET ${BASE}/seq`]: () => json(200, { event_seq: 4 } satisfies Schemas['LabOrderSeq']),
    'GET /api/v1/catalogue/tests': () => json(200, { items: [], total: 0 } satisfies Schemas['CataloguePage']),
    ...over,
  }, opts);
}

describe('one order at the lab', () => {
  test('order_reference_shown', async () => {
    setup();
    renderAt(PATH);
    const header = await screen.findByTestId('lab-order-header');
    expect(within(header).getByText('ABCD-1234')).toBeInTheDocument();
    expect(within(header).getByText('Order reference:', { exact: false })).toBeInTheDocument();
    expect(within(header).getByText('41 years, female')).toBeInTheDocument();
    expect(within(header).getByText('Routine')).toBeInTheDocument();
  });

  test('full_phone_only_after_accept', async () => {
    const user = userEvent.setup();
    let accepted = false;
    const server = setup(undefined, {
      [`GET ${BASE}`]: () => json(200, accepted ? labOrder({ status: 'ACCEPTED' })
        : labOrder({ status: 'SENT', patient: { ...labOrder().patient, phone: null } })),
      [`POST ${BASE}/accept`]: () => { accepted = true; return json(200, labOrder({ status: 'ACCEPTED' })); },
    });
    renderAt(PATH);
    const facts = await screen.findByTestId('lab-order-facts');
    expect(within(facts).getByText('98xxxxxx11')).toBeInTheDocument();
    expect(within(facts).getByText('The full number is shown once your lab accepts the order.')).toBeInTheDocument();
    expect(within(facts).queryByText('+919812300011')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Accept the order' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/accept`)).toHaveLength(1));
    expect(await screen.findByText('+919812300011')).toBeInTheDocument();
  });

  test('fasting_pregnancy_lmp_shown_with_the_tests', async () => {
    setup(labOrder({ fasting: 'YES', pregnancy: 'NO', lmp_date: '2026-11-20', clinical_note: 'Known diabetic' }));
    renderAt(PATH);
    const facts = await screen.findByTestId('lab-order-facts');
    expect(within(facts).getByText('Complete blood count')).toBeInTheDocument();
    expect(within(facts).getByText('Fasting').nextElementSibling).toHaveTextContent('Yes');
    expect(within(facts).getByText('Pregnant').nextElementSibling).toHaveTextContent('No');
    expect(within(facts).getByText('Last period began').nextElementSibling).toHaveTextContent('20 Nov 2026');
    expect(within(facts).getByText('Known diabetic')).toBeInTheDocument();
  });

  test('decline_needs_a_reason', async () => {
    const user = userEvent.setup();
    const server = setup(undefined, { [`POST ${BASE}/decline`]: () => json(200, labOrder({ status: 'AWAITING_PATIENT_CHOICE' })) });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Decline the order' }));
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByRole('button', { name: 'Decline it' })).toBeDisabled();   // no default reason
    await user.selectOptions(within(dialog).getByRole('combobox', { name: /Reason/ }), 'NO_CAPACITY');
    await user.type(within(dialog).getByLabelText(/Note/), 'Analyser down');
    await user.click(within(dialog).getByRole('button', { name: 'Decline it' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/decline`)).toHaveLength(1));
    expect(server.called(`POST ${BASE}/decline`)[0]!.body).toEqual({ reason: 'NO_CAPACITY', note: 'Analyser down' });
  });

  test('release_and_recollection_reasons_and_notes', async () => {
    const user = userEvent.setup();
    const server = setup(labOrder({ status: 'ACCEPTED' }), {
      [`POST ${BASE}/release`]: () => json(200, labOrder({ status: 'AWAITING_PATIENT_CHOICE' })),
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Give the order back' }));
    let dialog = screen.getByRole('dialog');
    await user.selectOptions(within(dialog).getByRole('combobox', { name: /Reason/ }), 'PATIENT_DID_NOT_ATTEND');
    await user.click(within(dialog).getByRole('button', { name: 'Give it back' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/release`)).toHaveLength(1));
    expect(server.called(`POST ${BASE}/release`)[0]!.body).toEqual({ reason: 'PATIENT_DID_NOT_ATTEND' });

    vi.unstubAllGlobals();
    const second = setup(labOrder({ status: 'SAMPLE_COLLECTED' }), {
      [`POST ${BASE}/recollection-needed`]: () => json(200, labOrder({ status: 'ACCEPTED', recollections: 1 })),
    });
    renderAt(PATH);
    await user.click((await screen.findAllByRole('button', { name: 'A new sample is needed' })).at(-1)!);
    dialog = screen.getByRole('dialog');
    await user.selectOptions(within(dialog).getByRole('combobox', { name: /Reason/ }), 'SAMPLE_HAEMOLYSED');
    await user.type(within(dialog).getByLabelText(/Note/), 'Haemolysed twice');
    await user.click(within(dialog).getByRole('button', { name: 'Ask for a new sample' }));
    await waitFor(() => expect(second.called(`POST ${BASE}/recollection-needed`)).toHaveLength(1));
    expect(second.called(`POST ${BASE}/recollection-needed`)[0]!.body).toEqual({ reason: 'SAMPLE_HAEMOLYSED', note: 'Haemolysed twice' });
  });

  test('recollection_count_and_limit_3_message', async () => {
    const user = userEvent.setup();
    setup(labOrder({ status: 'IN_TESTING', recollections: 3, recollection_reason: 'SAMPLE_CLOTTED' }), {
      [`POST ${BASE}/recollection-needed`]: () => refusal(409, 'RECOLLECTION_LIMIT_REACHED', 'limit'),
    });
    renderAt(PATH);
    const facts = await screen.findByTestId('lab-order-facts');
    expect(within(facts).getByText('New samples asked for').nextElementSibling).toHaveTextContent('3 of 3');
    expect(within(facts).getByText(/Latest reason: The sample clotted/)).toBeInTheDocument();
    expect(screen.getAllByText(/has had the most new samples allowed \(3\)/).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByRole('button', { name: 'A new sample is needed' })).toBeNull();
  });

  test('in_testing_offered_only_after_sample_collected', async () => {
    setup(labOrder({ status: 'ACCEPTED' }));
    const first = renderAt(PATH);
    expect(await screen.findByRole('button', { name: 'Sample collected' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'In testing' })).toBeNull();
    first.unmount();
    vi.unstubAllGlobals();
    setup(labOrder({ status: 'SAMPLE_COLLECTED' }));
    const second = renderAt(PATH);
    expect(await screen.findByRole('button', { name: 'In testing' })).toBeInTheDocument();
    second.unmount();
    vi.unstubAllGlobals();
    setup(labOrder({ status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'] }));
    renderAt(PATH);
    await screen.findByRole('button', { name: 'A new sample is needed' });
    expect(screen.queryByRole('button', { name: 'In testing' })).toBeNull();   // never moves a reported order back
  });

  test('sample_collected_offered_again_after_a_new_sample_request_in_report_ready', async () => {
    const user = userEvent.setup();
    const server = setup(labOrder({ status: 'REPORT_READY', recollections: 1, recollection_reason: 'SAMPLE_INSUFFICIENT',
      tests_reported: ['CBC'], tests_pending: ['HBA1C'] }), {
      [`POST ${BASE}/sample-collected`]: () => json(200, labOrder({ status: 'REPORT_READY', recollections: 1 })),
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'New sample collected' }));
    // web review r2 (UX2-10): asked first, naming the patient
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Yes, the sample is collected' }));
    await waitFor(() => expect(server.called(`POST ${BASE}/sample-collected`)).toHaveLength(1));
  });

  test('no_doctor_order_says_phone_the_patient', async () => {
    setup(labOrder({ no_doctor: true, doctor: null, clinic: null, ordered_through: { id: 'a1', name: 'Family Health' } }));
    renderAt(PATH);
    expect(await screen.findByText(/No doctor: this order came from the family app Family Health\..*phone the PATIENT/))
      .toBeInTheDocument();
  });

  test('ordered_through_and_minor_shown', async () => {
    setup(labOrder({ no_doctor: true, doctor: null, clinic: null, ordered_through: { id: 'a1', name: 'Family Health' },
      patient_is_minor: true }));
    renderAt(PATH);
    const facts = await screen.findByTestId('lab-order-facts');
    expect(within(facts).getByText('Ordered through').nextElementSibling).toHaveTextContent('Family Health');
    expect(screen.getByText('The patient is a child (under 18).')).toBeInTheDocument();
  });

  test('order_no_longer_here_404_says_no_longer_at_your_lab', async () => {
    setup(undefined, { [`GET ${BASE}`]: () => refusal(404, 'ORDER_NOT_FOUND', 'No order with this id at your lab') });
    renderAt(PATH);
    // kills: the generic not-found text
    expect(await screen.findByText('This order is no longer at your lab — the patient chose another lab or it was cancelled.'))
      .toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Open the report' })).toBeInTheDocument();
  });

  test('changed_banner_from_the_lab_seq_poll', async () => {
    let seq = 4;
    const server = setup(labOrder({ status: 'ACCEPTED' }), {
      [`GET ${BASE}/seq`]: () => json(200, { event_seq: seq } satisfies Schemas['LabOrderSeq']),
    });
    renderAt(PATH);
    await waitFor(() => expect(server.called(`GET ${BASE}/seq`).length).toBeGreaterThanOrEqual(1));
    expect(screen.queryByText(/This order changed since/)).toBeNull();
    seq = 5;
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    fireEvent(document, new Event('visibilitychange'));
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
    fireEvent(document, new Event('visibilitychange'));
    expect(await screen.findByText(/^This order changed since \d{2}:\d{2} IST\.$/)).toBeInTheDocument();
    expect(server.calls.filter((c) => c.path === `${BASE}/results`).length).toBe(1);   // the poll never reads results
  });

  test('accept_after_cancel_rereads', async () => {
    const user = userEvent.setup();
    let reads = 0;
    const server = setup(undefined, {
      [`GET ${BASE}`]: () => { reads += 1; return reads > 1 ? refusal(404, 'ORDER_NOT_FOUND', 'gone')
        : json(200, labOrder({ status: 'SENT' })); },
      [`POST ${BASE}/accept`]: () => refusal(409, 'ORDER_STATE_CONFLICT', 'Only an order not yet accepted can be accepted'),
    });
    renderAt(PATH);
    await user.click(await screen.findByRole('button', { name: 'Accept the order' }));
    await waitFor(() => expect(server.called(`GET ${BASE}`).length).toBe(2));
    expect(await screen.findByText(/is no longer at your lab/)).toBeInTheDocument();
  });

  test('lab_order_is_axe_clean', async () => {
    setup(labOrder({ status: 'SENT', fasting: 'YES', patient: { ...labOrder().patient, phone: null } }));
    renderAt(PATH);
    await screen.findByRole('button', { name: 'Accept the order' });
    await expectNoAxeViolations(document.body);
  });
});
