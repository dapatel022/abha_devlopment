import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, test } from 'vitest';
import { expectNoAxeViolations } from '../test/axe';
import { SENTINEL, sentinelValue, value } from '../test/sentinels';
import { PatientResultValue } from './PatientResultValue';
import { ResultValue } from './ResultValue';
import { clearTestNames, primeTestNames } from './testNames';

afterEach(() => clearTestNames());

describe('result values', () => {
  test('result_value_is_verbatim_with_the_test_name', async () => {
    primeTestNames([{ code: 'K', name: 'Potassium' }]);
    const { container } = render(<ResultValue value={value({ value_quantity: '0.5', comparator: '<', flag: 'LOW' })} />);
    expect(screen.getByText('Potassium')).toBeInTheDocument();
    expect(screen.getByText('K')).toHaveClass('mono');
    expect(container.querySelector('.result-number')!.textContent).toBe('< 0.5 mmol/L');
    expect(container.querySelector('.result-number')).toHaveClass('mono');
    expect(screen.getByText('3.5 to 5.0 mmol/L')).toBeInTheDocument();
    expect(screen.getByText('Low')).toBeInTheDocument();
    await expectNoAxeViolations(container);
  });

  test('values_are_never_converted_or_rounded', () => {
    primeTestNames([{ code: 'HB', name: 'Haemoglobin' }]);
    const { container } = render(<ResultValue value={value({ test_code: 'HB', value_quantity: '13.50', unit: 'g/dL',
      reference_low: '13.0', reference_high: '17.00' })} />);
    expect(container.querySelector('.result-number')!.textContent).toBe('13.50 g/dL');   // kills: Number('13.50') → 13.5
    expect(screen.getByText('13.0 to 17.00 g/dL')).toBeInTheDocument();
  });

  test('written_value_and_written_range_are_shown_as_sent', () => {
    const { container } = render(<ResultValue value={value({ value_quantity: null, value_text: 'Reactive',
      unit: null, reference_low: null, reference_high: null, reference_text: 'Non-reactive' })} />);
    expect(container.querySelector('.result-number')!.textContent).toBe('Reactive');
    expect(screen.getByText('Non-reactive')).toBeInTheDocument();
  });

  test('unit_missing_says_so', () => {
    const { container } = render(<ResultValue value={value({ unit: null })} />);
    expect(container.querySelector('.result-number')!.textContent).toBe('4.1 (no unit given)');
  });

  test('only_one_limit_says_which', () => {
    render(<ResultValue value={value({ reference_high: null })} />);
    expect(screen.getByText('3.5 or more mmol/L')).toBeInTheDocument();
  });

  test('no_range_says_so', () => {
    render(<ResultValue value={value({ reference_low: null, reference_high: null })} />);
    expect(screen.getByText('No range given')).toBeInTheDocument();
  });

  test('clinicians_see_the_labs_comment_and_interpretation', () => {
    render(<ResultValue value={value({ comment: 'Haemolysed sample', interpretation: 'L' })} />);
    expect(screen.getByText('Haemolysed sample')).toBeInTheDocument();
    expect(screen.getByText('L')).toBeInTheDocument();
  });

  test('the_test_code_alone_while_names_are_unknown', () => {
    const { container } = render(<ResultValue value={value({ test_code: 'ZINC' })} />);
    expect(container.querySelector('.test-name')!.textContent).toBe('ZINC');
  });

  test('patient_value_never_renders_free_text', async () => {
    // kills: reusing ResultValue on patient pages
    const { container } = render(<PatientResultValue name="Potassium" value={sentinelValue({ flag: 'HIGH' })} />);
    expect(container.textContent).not.toContain(SENTINEL);
    expect(screen.getByText('Potassium')).toBeInTheDocument();
    expect(container.querySelector('.result-number')!.textContent).toBe('4.1 mmol/L');
    expect(screen.getByText('3.5 to 5.0 mmol/L')).toBeInTheDocument();
    await expectNoAxeViolations(container);
  });

  test('patient_flags_in_plain_words', () => {
    const { container } = render(<PatientResultValue name="Potassium" value={value({ flag: 'HIGH' })} />);
    expect(container.textContent).toContain("Higher than the lab's usual range");
    expect(container.textContent).not.toMatch(/\bHigh\b/);
  });

  test('patient_value_shows_a_component_name_with_its_test', () => {
    render(<PatientResultValue name="Complete blood count" value={value({ test_code: 'CBC', analyte: 'Neutrophils',
      unit: '%', value_quantity: '55', reference_low: '40', reference_high: '70' })} />);
    expect(screen.getByText('Complete blood count — Neutrophils')).toBeInTheDocument();
  });
});
