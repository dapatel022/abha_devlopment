import '@testing-library/jest-dom/vitest';
import { cleanup, configure } from '@testing-library/react';
import { afterEach, vi } from 'vitest';

// findBy*/waitFor wait up to 5 s (the default 1 s fails on a heavily loaded host; a passing test costs no extra time).
configure({ asyncUtilTimeout: 5000 });

afterEach(() => {
  cleanup();
  if (typeof sessionStorage !== 'undefined') sessionStorage.clear();
  if (typeof localStorage !== 'undefined') localStorage.clear();
  // Web review r3 (AA-6): a test that sent the page into the back/forward cache leaves the document hidden.
  if (typeof document !== 'undefined') document.documentElement.style.visibility = '';
  vi.useRealTimers();
});
