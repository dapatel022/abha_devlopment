import type { KeyboardEvent } from 'react';

/**
 * Enter in a one-line field never submits a form (web review r1 Y-1, r2 Z-4): only the form's own button sends.
 * Put it on every `<form onSubmit>` whose submit writes (scripts/check-safety.mjs refuses a form without it unless an
 * `implicit-submit: allowed — <why>` comment stands right above the tag). A textarea keeps its new line; a button
 * pressed with Enter still works (it is a click).
 */
export function noImplicitSubmit(e: KeyboardEvent<HTMLFormElement>) {
  if (e.key !== 'Enter') return;
  const t = e.target as HTMLElement;
  if (t.tagName === 'INPUT' && !['submit', 'button'].includes((t as HTMLInputElement).type)) e.preventDefault();
}
