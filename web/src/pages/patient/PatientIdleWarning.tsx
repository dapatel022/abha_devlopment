import { useEffect, useId, useRef } from 'react';
import { createPortal } from 'react-dom';
import { PT } from '../../text/patient';

/**
 * A minute before the shared-phone idle end (web review r1, UX-21): an alertdialog, announced once; "Stay on this page"
 * has focus and keeps it. The countdown is not a live region (it is not read out every second).
 */
export function PatientIdleWarning({ secondsLeft, onStay }: { secondsLeft: number; onStay(): void }) {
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
        <h2 id={titleId}>{PT.idleTitle}</h2>
        <p id={bodyId}>{PT.idleBody}</p>
        <p aria-hidden="true" className="mono">{PT.idleCountdown(secondsLeft)}</p>
        <div className="dialog-actions">
          <button ref={button} type="button" className="primary" onClick={onStay}>{PT.idleStay}</button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
