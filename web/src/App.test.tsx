import { render, screen } from '@testing-library/react';
import { expect, test } from 'vitest';
import { App } from './App';

test('home_without_session_shows_sign_in', async () => {
  window.history.replaceState(null, '', '/');
  render(<App />);
  expect(await screen.findByRole('heading', { level: 1, name: 'Sign in' })).toBeInTheDocument();
});
