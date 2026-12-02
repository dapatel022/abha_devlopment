import { useEffect, useId, useRef } from 'react';
import { createPortal } from 'react-dom';
import { TEXT } from '../text/en';

/**
 * The 60-second warning before an idle sign-out: an alertdialog (announced once when it opens; the countdown itself is
 * not a live region, so it is not read out every second). Focus goes to "Stay signed in" and stays there.
 */
export function IdleWarning({ secondsLeft, onStay, criticalOpen }: {
  secondsLeft: number; onStay: () => void; criticalOpen: boolean;
}) {
  const titleId = useId();
  const bodyId = useId();
  const button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    button.current?.focus();
    const keep = (e: KeyboardEvent) => { if (e.key === 'Tab') { e.preventDefault(); button.current?.focus(); } };
    document.addEventListener('keydown', keep);
    return () => document.removeEventListener('keydown', keep);
  }, []);
  return createPortal(
    <div className="dialog-backdrop">
      <div className="dialog" role="alertdialog" aria-modal="true" aria-labelledby={titleId} aria-describedby={bodyId}>
        <h2 id={titleId}>{TEXT.idle.title}</h2>
        <div id={bodyId}>
          <p>{TEXT.idle.body}</p>
          {criticalOpen ? <p className="notice tone-critical">{TEXT.idle.critical}</p> : null}
        </div>
        <p aria-hidden="true" className="mono">{TEXT.idle.countdown(secondsLeft)}</p>
        <div className="dialog-actions">
          <button ref={button} type="button" className="primary" onClick={onStay}>{TEXT.idle.stay}</button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
