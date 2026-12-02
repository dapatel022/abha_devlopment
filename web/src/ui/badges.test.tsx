import { render, screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import type { OrderStatus, ResultFlag } from '../api/types';
import { FLAG_TEXT } from '../text/flags';
import { STATUS_TEXT } from '../text/statuses';
import { expectNoAxeViolations } from '../test/axe';
import { FlagBadge } from './FlagBadge';
import { StatusBadge } from './StatusBadge';
import { UrgencyBadge } from './UrgencyBadge';

describe('badges', () => {
  test('flag_badge_always_has_words', async () => {
    // kills: a colour-only badge
    for (const flag of Object.keys(FLAG_TEXT) as ResultFlag[]) {
      const { container, unmount } = render(<FlagBadge flag={flag} />);
      const badge = container.querySelector('.badge')!;
      expect(badge.textContent).toBe(FLAG_TEXT[flag].label);
      expect(badge.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
      expect(badge.className).toContain(`tone-${FLAG_TEXT[flag].tone}`);
      unmount();
    }
    const { container } = render(<FlagBadge flag="CRITICAL_HIGH" />);
    expect(container.textContent).toBe('Critical high');
    await expectNoAxeViolations(container);
  });

  test('a_missing_flag_says_the_lab_gave_none', () => {
    render(<FlagBadge flag={null} />);
    expect(screen.getByText('No flag from the lab')).toBeInTheDocument();
  });

  test('urgency_badge_has_words_and_icon', async () => {
    const { container } = render(<><UrgencyBadge urgency="URGENT" /><UrgencyBadge urgency="ROUTINE" /></>);
    const [urgent, routine] = container.querySelectorAll('.badge');
    expect(urgent!.textContent).toBe('Urgent');
    expect(urgent!.querySelector('svg')).not.toBeNull();
    expect(routine!.textContent).toBe('Routine');
    expect(routine!.querySelector('svg')).not.toBeNull();
    await expectNoAxeViolations(container);
  });

  test('status_badge_has_words_and_icon_for_every_status', async () => {
    for (const status of Object.keys(STATUS_TEXT) as OrderStatus[]) {
      const { container, unmount } = render(<StatusBadge status={status} />);
      expect(container.textContent).toBe(STATUS_TEXT[status].label);
      expect(container.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
      unmount();
    }
    const { container } = render(<StatusBadge status="CLOSED_NOT_PERFORMED" />);
    await expectNoAxeViolations(container);
  });
});
