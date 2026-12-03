import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, test, vi } from 'vitest';
import { ApiError } from '../api/errors';
import { expectNoAxeViolations } from '../test/axe';
import { ConfirmDialog } from './ConfirmDialog';

function Harness({ onConfirm = vi.fn(), busy = false }: { onConfirm?: () => void; busy?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>Cancel order</button>
      <button type="button">Elsewhere</button>
      <ConfirmDialog open={open} title="Cancel this order?" confirmLabel="Yes, cancel it" busy={busy}
        onConfirm={onConfirm} onCancel={() => setOpen(false)}>
        <p>The patient will be told.</p>
        <label>Reason <input /></label>
      </ConfirmDialog>
    </>
  );
}

describe('ConfirmDialog', () => {
  test('confirm_dialog_traps_focus_and_escape_cancels', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const opener = screen.getByRole('button', { name: 'Cancel order' });
    await user.click(opener);
    const dialog = screen.getByRole('dialog', { name: 'Cancel this order?' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
    // Tab around many times: focus never leaves the dialog (kills: no focus trap)
    for (let i = 0; i < 6; i += 1) {
      await user.tab();
      expect(dialog).toContainElement(document.activeElement as HTMLElement);
    }
    for (let i = 0; i < 6; i += 1) {
      await user.tab({ shift: true });
      expect(dialog).toContainElement(document.activeElement as HTMLElement);
    }
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(opener).toHaveFocus();   // focus returns to what opened it
  });

  test('the_safe_choice_has_focus_first', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: 'Cancel order' }));
    expect(screen.getByRole('button', { name: 'Go back' })).toHaveFocus();
  });

  test('confirm_calls_once_and_busy_disables', async () => {
    const user = userEvent.setup();
    const onConfirm = vi.fn();
    const { rerender } = render(<Harness onConfirm={onConfirm} />);
    await user.click(screen.getByRole('button', { name: 'Cancel order' }));
    await user.click(screen.getByRole('button', { name: 'Yes, cancel it' }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    rerender(<Harness onConfirm={onConfirm} busy />);
    expect(screen.getByRole('button', { name: 'Yes, cancel it' })).toBeDisabled();
    await user.keyboard('{Escape}');
    expect(screen.getByRole('dialog')).toBeInTheDocument();   // a pending write is not abandoned by Escape
  });

  test('axe_clean', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: 'Cancel order' }));
    await expectNoAxeViolations(document.body);
  });

  test('a_failed_confirmed_action_shows_its_reason_inside_the_dialog_and_focuses_it', async () => {
    // web review r1, Y-7 / UX-3: the reason must not hide behind the backdrop.
    const user = userEvent.setup();
    function Failing() {
      const [open, setOpen] = useState(true);
      const [error, setError] = useState<ApiError | null>(null);
      return (
        <ConfirmDialog open={open} title="Send it?" confirmLabel="Yes" onCancel={() => setOpen(false)}
          onConfirm={() => setError(new ApiError(409, 'ORDER_STATE_CONFLICT', 'The order moved on.', null))} error={error}>
          <p>It goes to the lab.</p>
        </ConfirmDialog>
      );
    }
    render(<Failing />);
    await user.click(screen.getByRole('button', { name: 'Yes' }));
    const dialog = screen.getByRole('dialog', { name: 'Send it?' });
    const alert = within(dialog).getByRole('alert');
    expect(alert).toHaveTextContent('The order moved on.');
    expect(alert).toHaveFocus();
    // The dialog stays open for a retry or a cancel.
    expect(within(dialog).getByRole('button', { name: 'Yes' })).toBeEnabled();
  });

  test('the_dialog_is_described_by_its_body', async () => {
    // web review r1, UX-29: the consequence sentence is announced with the dialog.
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: 'Cancel order' }));
    expect(screen.getByRole('dialog')).toHaveAccessibleDescription(/The patient will be told\./);
  });

  test('focus_goes_to_the_page_heading_when_the_opener_is_gone', async () => {
    // web review r1, UX-29: the opener was removed by the action — focus must not fall to <body>.
    const user = userEvent.setup();
    function Gone() {
      const [open, setOpen] = useState(false);
      const [done, setDone] = useState(false);
      return (
        <main>
          <h1 tabIndex={-1}>Orders</h1>
          {done ? null : <button type="button" onClick={() => setOpen(true)}>Remove</button>}
          <ConfirmDialog open={open} title="Remove?" confirmLabel="Yes" onCancel={() => setOpen(false)}
            onConfirm={() => { setDone(true); setOpen(false); }} />
        </main>
      );
    }
    render(<Gone />);
    await user.click(screen.getByRole('button', { name: 'Remove' }));
    await user.click(screen.getByRole('button', { name: 'Yes' }));
    expect(screen.getByRole('heading', { name: 'Orders' })).toHaveFocus();
  });
});
