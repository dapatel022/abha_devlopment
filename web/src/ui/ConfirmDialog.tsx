import { useEffect, useId, useRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import type { ApiError } from '../api/errors';
import { TEXT } from '../text/en';
import { Icon } from './Icon';
import { messageOf } from './useWrite';

const FOCUSABLE = 'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), '
  + 'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** Where focus goes when what opened the dialog is gone (removed by the action itself): the page's heading. */
function fallbackFocus(): void {
  const heading = document.querySelector<HTMLElement>('main h1, h1');
  if (heading) {
    if (!heading.hasAttribute('tabindex')) heading.setAttribute('tabindex', '-1');
    heading.focus();
    return;
  }
  document.querySelector<HTMLElement>('main')?.focus();
}

/**
 * A modal question. Focus moves in (to the safe choice, "Go back"), stays in (Tab and Shift+Tab wrap), and returns to
 * what opened it — or to the page heading when that is gone. Escape cancels — except while the confirmed write is
 * pending (`busy`): it is never abandoned. A failed confirmed write shows its reason INSIDE the dialog (`error`, focused
 * so it is read out) and the dialog stays open for a retry or a cancel (web review r1, Y-7 / UX-3). The body describes
 * the dialog (`aria-describedby`): its consequence sentence is announced with the title (UX-29).
 */
export function ConfirmDialog({ open, title, children, confirmLabel, cancelLabel = TEXT.dialog.cancel, onConfirm,
  onCancel, busy = false, danger = false, error = null, confirmDisabled = false }: {
  open: boolean; title: string; children?: ReactNode; confirmLabel: string; cancelLabel?: string;
  onConfirm: () => void; onCancel: () => void; busy?: boolean; danger?: boolean;
  /** The failure of the confirmed write: an API error, or our own sentence. */
  error?: ApiError | string | null;
  /** The confirm button waits (e.g. for a choice the dialog asks for, or a read it shows). */
  confirmDisabled?: boolean;
}) {
  const titleId = useId();
  const bodyId = useId();
  const ref = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const errorRef = useRef<HTMLDivElement>(null);
  const busyRef = useRef(busy);
  busyRef.current = busy;
  const cancelCb = useRef(onCancel);
  cancelCb.current = onCancel;
  const message = error === null || error === undefined ? null : typeof error === 'string' ? error : messageOf(error);

  useEffect(() => {
    if (!open) return undefined;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    cancelRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      const box = ref.current;
      if (!box) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        if (!busyRef.current) cancelCb.current();
        return;
      }
      if (e.key !== 'Tab') return;
      const items = [...box.querySelectorAll<HTMLElement>(FOCUSABLE)];
      if (items.length === 0) { e.preventDefault(); return; }
      const first = items[0]!;
      const last = items[items.length - 1]!;
      const inside = box.contains(document.activeElement);
      if (e.shiftKey && (document.activeElement === first || !inside)) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && (document.activeElement === last || !inside)) { e.preventDefault(); first.focus(); }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      if (opener && document.contains(opener) && opener !== document.body) opener.focus();
      else fallbackFocus();
    };
  }, [open]);

  useEffect(() => {
    if (open && message) errorRef.current?.focus();
  }, [open, message]);

  if (!open) return null;
  return createPortal(
    <div className="dialog-backdrop">
      <div ref={ref} className="dialog" role="dialog" aria-modal="true" aria-labelledby={titleId}
        aria-describedby={bodyId}>
        <h2 id={titleId}>{title}</h2>
        <div id={bodyId} className="dialog-body">{children}</div>
        {message ? (
          <div ref={errorRef} role="alert" tabIndex={-1} className="notice tone-warning">
            <Icon name="alert" /><p>{message}</p>
          </div>
        ) : null}
        <div className="dialog-actions">
          <button ref={cancelRef} type="button" onClick={onCancel} disabled={busy}>{cancelLabel}</button>
          <button type="button" className={danger ? 'danger' : 'primary'} onClick={onConfirm}
            disabled={busy || confirmDisabled}>
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
