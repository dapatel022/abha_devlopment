import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { bootScrub } from './boot';
import { ROOT_OPTIONS } from './rootOptions';
import { TEXT } from './text/en';
import './styles.css';

/**
 * Old browsers: the app needs fetch and AbortController (request time-outs); the dashboards also need
 * crypto.randomUUID (Idempotency-Key). The patient pages never send one, so they do not need it (UX-32).
 */
function supported(): boolean {
  const basic = typeof fetch === 'function' && typeof AbortController === 'function';
  if (window.location.pathname === '/o' || window.location.pathname.startsWith('/o/')) return basic;
  return basic && typeof crypto === 'object' && typeof crypto.randomUUID === 'function';
}

// Before anything else: a patient link's token leaves the address bar even if a later chunk fails (Y-12, SEC-5).
bootScrub();

const root = document.getElementById('root');
if (root) {
  if (supported()) {
    createRoot(root, ROOT_OPTIONS).render(<StrictMode><App /></StrictMode>);
  } else {
    root.textContent = TEXT.unsupportedBrowser;
  }
}
