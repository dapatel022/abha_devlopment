/**
 * Test names for dashboard pages, from GET /api/v1/catalogue/tests (incl. retired tests, so old orders keep their
 * names), loaded once per session and held in memory only. Patient pages never use this: the patient's order carries
 * its tests' names (PatientOrderOut.tests) and the patient has no dashboard session.
 */
import { useSyncExternalStore } from 'react';
import { api } from '../api/client';
import type { CataloguePage } from '../api/types';

let names: Map<string, string> = new Map();
let state: 'idle' | 'loading' | 'loaded' = 'idle';
const listeners = new Set<() => void>();
let version = 0;

function changed() {
  version += 1;
  for (const l of [...listeners]) l();
}

export function primeTestNames(entries: Array<{ code: string; name: string }>): void {
  names = new Map(entries.map((e) => [e.code, e.name]));
  state = 'loaded';
  changed();
}

/** On sign-out or a membership switch. */
export function clearTestNames(): void {
  names = new Map();
  state = 'idle';
  changed();
}

function load(): void {
  if (state !== 'idle') return;
  state = 'loading';
  api<CataloguePage>('GET', '/api/v1/catalogue/tests?include_retired=true')
    .then((page) => primeTestNames(page.items.map((t) => ({ code: t.code, name: t.name }))))
    .catch(() => { state = 'idle'; });   // names stay codes; a later page asks again
}

function subscribe(cb: () => void) {
  listeners.add(cb);
  return () => { listeners.delete(cb); };
}

/** The catalogue name for `code`, or null while unknown (the caller shows the code). */
export function useTestName(code: string, enabled = true): string | null {
  useSyncExternalStore(subscribe, () => version);
  if (enabled && state === 'idle') load();
  return names.get(code) ?? null;
}
