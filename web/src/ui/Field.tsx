import { useEffect, useId, type ReactNode } from 'react';
import { useBlocker } from 'react-router';
import { TEXT } from '../text/en';
import { ConfirmDialog } from './ConfirmDialog';
import { Icon } from './Icon';

export interface FieldControlProps {
  id: string;
  required: boolean;
  'aria-required': boolean;
  'aria-invalid': boolean;
  'aria-describedby'?: string;
}

/** A labelled control: visible label (with "required"), hint and error linked by aria-describedby. */
export function Field({ label, hint, error, required = false, children }: {
  label: string; hint?: string; error?: string | null; required?: boolean;
  children: (props: FieldControlProps) => ReactNode;
}) {
  const id = useId();
  const hintId = `${id}-hint`;
  const errorId = `${id}-error`;
  const describedBy = [hint ? hintId : null, error ? errorId : null].filter(Boolean).join(' ');
  return (
    <div className={error ? 'field has-error' : 'field'}>
      <label htmlFor={id}>
        {label}
        {required ? <span className="required"> <span aria-hidden="true">*</span><span className="sr-only">{TEXT.form.required}</span></span> : null}
      </label>
      {hint ? <p id={hintId} className="hint">{hint}</p> : null}
      {children({ id, required, 'aria-required': required, 'aria-invalid': Boolean(error),
        ...(describedBy ? { 'aria-describedby': describedBy } : {}) })}
      {error ? <p id={errorId} className="field-error"><Icon name="alert" /> {error}</p> : null}
    </div>
  );
}

/**
 * A form with unsaved input warns before leaving: in-app navigation asks with a dialog; closing or reloading the tab
 * asks the browser. Nothing is ever saved as a draft (Global Constraints: no form drafts anywhere).
 * Returns the dialog element for the page to render.
 */
export function useDirtyGuard(dirty: boolean): ReactNode {
  const blocker = useBlocker(({ currentLocation, nextLocation }) => dirty
    && currentLocation.pathname !== nextLocation.pathname);
  useEffect(() => {
    if (!dirty) return undefined;
    const onUnload = (e: BeforeUnloadEvent) => { e.preventDefault(); };
    window.addEventListener('beforeunload', onUnload);
    return () => window.removeEventListener('beforeunload', onUnload);
  }, [dirty]);
  return (
    <ConfirmDialog open={blocker.state === 'blocked'} title={TEXT.form.leaveTitle} confirmLabel={TEXT.form.leave}
      cancelLabel={TEXT.form.stay} danger onConfirm={() => blocker.proceed?.()} onCancel={() => blocker.reset?.()}>
      <p>{TEXT.form.leaveBody}</p>
    </ConfirmDialog>
  );
}
