import { render, screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { ShownOnce } from './ShownOnce';

describe('ShownOnce (web review r1, SEC-11)', () => {
  test('the_live_region_never_holds_the_secret', () => {
    render(<ShownOnce title="Your new key" value="onk_SECRETSECRETSECRET" onDone={() => {}} />);
    // kills: role="status" wrapping the secret (a screen reader would speak the key aloud).
    for (const region of [...screen.queryAllByRole('status'), ...screen.queryAllByRole('alert')]) {
      expect(region.textContent).not.toContain('onk_SECRETSECRETSECRET');
    }
    expect(screen.getByRole('status')).toHaveTextContent(/shown below/i);
    expect(screen.getByText('onk_SECRETSECRETSECRET')).toBeInTheDocument();
  });
});
