import type { ReactNode } from 'react';
import { TEXT } from '../text/en';

/**
 * A secret (an API key, a webhook signing secret) shown ONCE: held only by the parent's state, never stored; "I have
 * stored it" drops it from memory and from the screen.
 */
export function ShownOnce({ title, value, children, onDone }: {
  title: string; value: string; children?: ReactNode; onDone(): void;
}) {
  return (
    <div className="notice tone-warning key-once" role="status">
      <h2>{title}</h2>
      <p><strong>{TEXT.shownOnce.storeNow}</strong></p>
      <p><code className="secret">{value}</code></p>
      {children}
      <button type="button" className="primary" onClick={onDone}>{TEXT.shownOnce.done}</button>
    </div>
  );
}
