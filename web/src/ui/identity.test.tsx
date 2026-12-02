import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { render, screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { expectNoAxeViolations } from '../test/axe';
import { IndiaTime } from './IndiaTime';
import { Money } from './Money';
import { LabCode, OrderReference } from './OrderCode';
import { PatientHeader } from './PatientHeader';
import { PersonName } from './PersonName';

describe('identity and display', () => {
  test('person_name_renders_devanagari_whole', () => {
    const name = 'सुनीता देवी';
    const { container } = render(<PersonName name={name} />);
    const el = container.querySelector('[dir="auto"]')!;
    expect(el.textContent).toBe(name);   // kills: truncating or splitting a name by bytes
  });

  test('html_like_text_is_shown_as_text', () => {
    const { container } = render(<PersonName name={'<img src=x onerror=alert(1)>'} />);
    expect(container.querySelector('img')).toBeNull();
    expect(container.textContent).toBe('<img src=x onerror=alert(1)>');
  });

  test('patient_header_is_sticky_and_names_the_reference', async () => {
    const { container } = render(<PatientHeader name="Asha Rao" ageSex="34 y, female" shortRef="ABCD-EFGH" />);
    const header = screen.getByRole('region', { name: 'Patient' });
    expect(header).toHaveClass('patient-header');
    expect(header.textContent).toContain('Asha Rao');
    expect(header.textContent).toContain('34 y, female');
    expect(header.textContent).toContain('Order reference');
    expect(header.textContent).toContain('ABCD-EFGH');
    const css = readFileSync(join(process.cwd(), 'src', 'styles.css'), 'utf8');
    expect(css).toMatch(/\.patient-header\s*\{[^}]*position:\s*sticky;[^}]*top:\s*0/);
    await expectNoAxeViolations(container);
  });

  test('order_reference_and_lab_code_are_labelled_differently', () => {
    const { container } = render(<><OrderReference value="ABCD-EFGH" /><LabCode value="WXYZ2345" /></>);
    expect(container.textContent).toContain('Order reference');
    expect(container.textContent).toContain('ABCD-EFGH');
    expect(container.textContent).toContain('Code to show at the lab');
    expect(container.textContent).toContain('WXYZ-2345');
    expect(container.querySelectorAll('.mono')).toHaveLength(2);
  });

  test('money_and_time_render_formatted', async () => {
    const { container } = render(<p><Money paise={123456789} /> at <IndiaTime iso="2026-12-03T08:35:00Z" /></p>);
    expect(container.textContent).toBe('₹12,34,567.89 at 3 Dec 2026, 14:05 IST');
    expect(container.querySelector('time')!.getAttribute('datetime')).toBe('2026-12-03T08:35:00Z');
    await expectNoAxeViolations(container);
  });
});
