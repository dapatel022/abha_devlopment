import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { resetServerClock } from '../api/client';
import type { Schemas } from '../api/types';
import { CO } from '../text/clinicOrder';
import { PdfLink } from './PdfLink';

afterEach(() => { vi.useRealTimers(); resetServerClock(); });

const GOOD = '/api/v1/files/onf_abcdefghijklmnopqrstuvwxyz012345';

describe('PdfLink (WD-7, W-12)', () => {
  test('pdf_link_refuses_other_urls', async () => {
    const user = userEvent.setup();
    for (const url of ['https://evil.example/onf_abcdefghijklmnopqrstuvwxyz', '/api/v1/files/../admin/onf_abcdefghijklmnopqrstu',
      'javascript:alert(1)', '/api/v1/files/onf_short', '//evil.example/api/v1/files/onf_abcdefghijklmnopqrstuvwxyz']) {
      const request = vi.fn(async () => ({ url, expires_at: '2099-01-01T00:00:00Z' } satisfies Schemas['DownloadLink']));
      const { unmount } = render(<PdfLink request={request} text={CO.results.pdf} />);
      await user.click(screen.getByRole('button', { name: 'Get the report PDF' }));
      // kills: opening whatever URL the API returned
      expect(await screen.findByRole('alert')).toHaveTextContent(/does not trust/);
      expect(screen.queryByRole('link')).toBeNull();
      unmount();
    }
  });

  test('pdf_link_is_fetched_on_press_and_expires', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const request = vi.fn(async () => ({ url: GOOD,
      expires_at: new Date(Date.now() + 5 * 60_000).toISOString() } satisfies Schemas['DownloadLink']));
    render(<PdfLink request={request} text={CO.results.pdf} />);
    expect(request).not.toHaveBeenCalled();        // nothing is fetched before the press
    await user.click(screen.getByRole('button', { name: 'Get the report PDF' }));
    const link = await screen.findByRole('link', { name: 'Open the PDF' });
    expect(request).toHaveBeenCalledTimes(1);
    expect(link).toHaveAttribute('href', GOOD);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.getByText('The link works for 5 more minutes.')).toBeInTheDocument();
    await act(async () => { vi.advanceTimersByTime(5 * 60_000 + 2_000); });
    // The countdown timer is installed by an effect just after the link appears; on a loaded host it may start after
    // the jump above, so wait for its first tick rather than assume it ran during the jump.
    await waitFor(() => expect(screen.queryByRole('link', { name: 'Open the PDF' })).toBeNull());
    expect(screen.getByText(/The link has expired/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Get the report PDF' })).toBeInTheDocument();
  });
});

describe('no embedded documents anywhere (WD-7)', () => {
  function* sources(dir: string): Generator<string> {
    for (const name of readdirSync(dir)) {
      const path = join(dir, name);
      if (statSync(path).isDirectory()) { yield* sources(path); continue; }
      if (/\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name) && !name.endsWith('.d.ts')) yield path;
    }
  }

  test('no_iframe_embed_or_object_anywhere', () => {
    const root = join(process.cwd(), 'src');
    const found: string[] = [];
    for (const path of sources(root)) {
      const text = readFileSync(path, 'utf8');
      if (/<(iframe|embed|object)\b/i.test(text)) found.push(path.slice(root.length));
    }
    expect(found).toEqual([]);
  });
});
