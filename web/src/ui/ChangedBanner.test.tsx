import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, test, vi } from 'vitest';
import { expectNoAxeViolations } from '../test/axe';
import { ChangedBanner } from './ChangedBanner';

describe('ChangedBanner', () => {
  test('changed_banner_cannot_be_dismissed_and_announces_once', async () => {
    const user = userEvent.setup();
    const onReload = vi.fn();
    const { container, rerender } = render(
      <ChangedBanner since="2026-12-03T08:35:00Z" onReload={onReload} label="This order" />);
    const banner = screen.getByRole('status');
    expect(banner).toHaveTextContent('This order changed since 14:05 IST');
    // Only one button, and it re-reads; nothing closes the banner (kills: a dismiss button).
    const buttons = screen.getAllByRole('button');
    expect(buttons).toHaveLength(1);
    expect(buttons[0]).toHaveTextContent('Reload');
    await user.click(buttons[0]!);
    expect(onReload).toHaveBeenCalledTimes(1);
    await user.keyboard('{Escape}');
    expect(screen.getByRole('status')).toBeInTheDocument();

    const changes: MutationRecord[] = [];
    const observer = new MutationObserver((m) => changes.push(...m));
    observer.observe(container, { subtree: true, childList: true, characterData: true, attributes: true });
    rerender(<ChangedBanner since="2026-12-03T08:35:00Z" onReload={onReload} label="This order" />);
    rerender(<ChangedBanner since="2026-12-03T08:35:00Z" onReload={() => {}} label="This order" />);
    await Promise.resolve();
    expect(changes).toHaveLength(0);   // kills: a live region re-announcing on every render
    rerender(<ChangedBanner since="2026-12-03T09:00:00Z" onReload={onReload} label="This order" />);
    await Promise.resolve();
    observer.disconnect();
    expect(changes.length).toBeGreaterThan(0);
    expect(screen.getByRole('status')).toHaveTextContent('This order changed since 14:30 IST');
    await expectNoAxeViolations(container);
  });
});
