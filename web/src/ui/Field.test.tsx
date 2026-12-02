import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { RouterProvider, createMemoryRouter, Link } from 'react-router';
import { describe, expect, test } from 'vitest';
import { expectNoAxeViolations } from '../test/axe';
import { Field, useDirtyGuard } from './Field';

describe('Field', () => {
  test('field_links_error_and_required', async () => {
    const { container } = render(
      <Field label="Patient phone" hint="10 digits, Indian mobile" error="Enter 10 digits" required>
        {(p) => <input type="tel" {...p} />}
      </Field>);
    const input = screen.getByRole('textbox', { name: /Patient phone/ });
    expect(input).toBeRequired();
    expect(input).toHaveAttribute('aria-invalid', 'true');
    expect(input).toHaveAccessibleDescription('10 digits, Indian mobile Enter 10 digits');
    expect(screen.getByText('Enter 10 digits').closest('[id]')).toBeInTheDocument();
    expect(container.querySelector('label')!.textContent).toContain('(required)');
    await expectNoAxeViolations(container);
  });

  test('without_an_error_it_is_not_invalid', () => {
    render(<Field label="Note">{(p) => <textarea {...p} />}</Field>);
    const box = screen.getByRole('textbox', { name: 'Note' });
    expect(box).toHaveAttribute('aria-invalid', 'false');
    expect(box).not.toBeRequired();
  });
});

function Form() {
  const [text, setText] = useState('');
  const prompt = useDirtyGuard(text !== '');
  return (
    <main>
      <label>Note <input value={text} onChange={(e) => setText(e.target.value)} /></label>
      <Link to="/elsewhere">Go elsewhere</Link>
      {prompt}
    </main>
  );
}

function renderForm() {
  const router = createMemoryRouter([
    { path: '/', element: <Form /> },
    { path: '/elsewhere', element: <h1>Elsewhere</h1> },
  ]);
  return render(<RouterProvider router={router} />);
}

describe('useDirtyGuard', () => {
  test('dirty_guard_warns_before_leaving', async () => {
    const user = userEvent.setup();
    renderForm();
    await user.type(screen.getByLabelText('Note'), 'x');
    await user.click(screen.getByRole('link', { name: 'Go elsewhere' }));
    expect(screen.getByRole('dialog', { name: 'Leave without saving?' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Stay on this page' }));
    expect(screen.getByLabelText('Note')).toHaveValue('x');
    await user.click(screen.getByRole('link', { name: 'Go elsewhere' }));
    await user.click(screen.getByRole('button', { name: 'Leave' }));
    expect(screen.getByRole('heading', { name: 'Elsewhere' })).toBeInTheDocument();
  });

  test('a_clean_form_leaves_without_asking', async () => {
    const user = userEvent.setup();
    renderForm();
    await user.click(screen.getByRole('link', { name: 'Go elsewhere' }));
    expect(screen.getByRole('heading', { name: 'Elsewhere' })).toBeInTheDocument();
  });

  test('closing_the_tab_with_a_dirty_form_asks_the_browser', async () => {
    const user = userEvent.setup();
    renderForm();
    const clean = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(clean);
    expect(clean.defaultPrevented).toBe(false);
    await user.type(screen.getByLabelText('Note'), 'x');
    const dirty = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(dirty);
    expect(dirty.defaultPrevented).toBe(true);
  });
});
