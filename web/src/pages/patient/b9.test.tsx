/** Plan WEB B9 web half (review r1 API-4, UX-7): each value names its test as the API sends it, and the results page
 *  says WHOSE results these are (the API's header: short name, birth year or age band, order reference). */
import { screen, within } from '@testing-library/react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Schemas } from '../../api/types';
import { expectNoAxeViolations } from '../../test/axe';
import { PATIENT_HEADER, PATIENT_TEST_NAMES, apiShaped, patientOrder, patientValue, storePatientSession } from '../../test/patient';
import { renderAt } from '../../test/render';
import { fakeServer, json } from '../../test/server';

afterEach(() => { vi.unstubAllGlobals(); });

const ORDER = patientOrder({ status: 'REPORT_READY', results_available: true, can_choose_lab: false,
  can_decide_later: false, can_cancel: false });
const R1 = 'aaaaaaaa-0000-4000-8000-0000000000b9';

function report(over: Partial<Schemas['PatientReportOut']> = {}): Schemas['PatientReportOut'] {
  return { id: R1, version: 1, tests: ['CBC'], critical: false, created_at: '2026-12-03T08:35:00Z',
    values: [patientValue({ test_code: 'HB', test_name: 'Haemoglobin', value_quantity: '13.1', unit: 'g/dL',
      reference_low: '12.0', reference_high: '15.0', flag: 'NORMAL' })], correction: null, corrected_later: [], ...over };
}

function results(over: Partial<Schemas['PatientResultsOut']> = {}): Schemas['PatientResultsOut'] {
  return apiShaped({ order_id: ORDER.id, status: 'REPORT_READY', tests_reported: ['CBC'], tests_pending: ['HBA1C'],
    tests_not_performed: [], complete: false, reports: [report()], critical_notice: null, patient: PATIENT_HEADER,
    test_names: { ...PATIENT_TEST_NAMES, HB: 'Haemoglobin' }, ...over });
}

function open(r: Schemas['PatientResultsOut'], order = ORDER) {
  storePatientSession();
  fakeServer({
    'GET /api/v1/patient/order': () => json(200, order),
    'GET /api/v1/patient/order/results': () => json(200, r),
    'GET /api/v1/patient/order/abha': () => json(200, { can_add: false, reason: 'NO_ABHA_NUMBER', question: null,
      decision: null, recorded_at: null, publish_status: null, message: 'No ABHA.', abha_mask: null,
      abha_address_mask: null, abha_verified: false } satisfies Schemas['AbhaOut']),
  });
  return renderAt('/o');
}

/** Every text node of the page, trimmed — to prove a bare code never stands alone. */
function textNodes(): string[] {
  const out: string[] = [];
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) if (n.textContent?.trim()) out.push(n.textContent.trim());
  return out;
}

describe('each value names its test (API-4)', () => {
  test('component_value_shows_its_test_name_never_the_bare_code', async () => {
    // HB under CBC: the order lists only CBC, so a name taken from the order's tests would fall back to "HB".
    open(results());
    const v = await screen.findByTestId(`value-${R1}-HB`);
    expect(v).toHaveTextContent('Haemoglobin');
    expect(textNodes()).not.toContain('HB');
  });

  test('an_analyte_equal_to_the_test_name_is_not_said_twice', async () => {
    open(results({ reports: [report({ values: [patientValue({ test_code: 'HB', test_name: 'Haemoglobin',
      analyte: 'Haemoglobin' })] })] }));
    const v = await screen.findByTestId(`value-${R1}-HB`);
    expect(v).not.toHaveTextContent('Haemoglobin — Haemoglobin');
  });

  test('a_panel_analyte_still_follows_the_test_name', async () => {
    open(results({ reports: [report({ values: [patientValue({ test_code: 'CBC', analyte: 'Neutrophils' })] })] }));
    expect(await screen.findByTestId(`value-${R1}-CBC`)).toHaveTextContent('Complete blood count — Neutrophils');
  });

  test('pending_and_not_performed_and_headings_are_named_from_the_answers_test_names', async () => {
    // WBC is not one of the order's tests: only the answer's `test_names` can name it.
    open(results({ tests_pending: ['WBC'], tests_not_performed: ['ZZX'], reports: [report({ tests: ['CBC', 'WBC'] })],
      test_names: { CBC: 'Complete blood count', HB: 'Haemoglobin', WBC: 'White blood cell count', ZZX: 'Vitamin Z' } }));
    expect(await screen.findByText('White blood cell count', { exact: false, selector: 'p' })).toHaveTextContent(
      'Still waiting for: White blood cell count');
    expect(screen.getByText(/The lab could not do/).closest('p')).toHaveTextContent('Vitamin Z');
    expect(screen.getByRole('heading', { name: 'Complete blood count, White blood cell count' })).toBeInTheDocument();
  });
});

describe('whose results these are (UX-7)', () => {
  test('patient_results_show_whose_results_in_a_sticky_header', async () => {
    const { container } = open(results());
    const header = await screen.findByRole('region', { name: 'Whose results these are' });
    expect(header).toHaveClass('patient-header');
    expect(header).toHaveTextContent('Results for');
    expect(header).toHaveTextContent('Meena T.');
    expect(header).toHaveTextContent('born 1988');
    expect(within(header).getByText('0A0A-0A0A')).toBeInTheDocument();
    // The header comes before the results heading (it stays at the top while the page scrolls).
    const heading = screen.getByRole('heading', { name: 'Your results' });
    expect(header.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await expectNoAxeViolations(container);
  });

  test('an_age_band_is_said_when_no_birth_year_was_recorded', async () => {
    open(results({ patient: { name: 'Ravi', birth_year: null, age_band: '30-39', short_ref: '0A0A0A0A' } }));
    const header = await screen.findByRole('region', { name: 'Whose results these are' });
    expect(header).toHaveTextContent('age 30-39');
    expect(header).not.toHaveTextContent('born');
  });

  test('a_name_in_another_script_renders_whole', async () => {
    open(results({ patient: { ...PATIENT_HEADER, name: 'मीना ट.' } }));
    const header = await screen.findByRole('region', { name: 'Whose results these are' });
    expect(header).toHaveTextContent('मीना ट.');
  });
});
