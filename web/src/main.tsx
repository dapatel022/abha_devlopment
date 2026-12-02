import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { TEXT } from './text/en';
import './styles.css';

/** Old browsers: the app needs fetch, AbortController (request time-outs) and crypto.randomUUID (Idempotency-Key). */
function supported(): boolean {
  return typeof fetch === 'function'
    && typeof AbortController === 'function'
    && typeof crypto === 'object' && typeof crypto.randomUUID === 'function';
}

const root = document.getElementById('root');
if (root) {
  if (supported()) {
    createRoot(root).render(<StrictMode><App /></StrictMode>);
  } else {
    root.textContent = TEXT.unsupportedBrowser;
  }
}
