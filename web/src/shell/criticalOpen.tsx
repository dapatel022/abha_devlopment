/**
 * Whether anything on screen shows an unacknowledged critical result (web review r1, UX-27; plan WEB C2): the idle
 * warning then says that the network keeps escalating it on its own after a sign-out. Several parts may know it at once
 * — the order page, the orders list, the shell's background banner (B3 counts) — so each reports under its OWN id and
 * the shell ORs them: one part leaving never hides what another still shows.
 */
import { createContext, useCallback, useContext, useEffect, useId, useState } from 'react';

type Report = (id: string, open: boolean) => void;

export const CriticalOpenContext = createContext<Report>(() => undefined);

/** A page or banner says whether it shows an unacknowledged critical result (withdrawn when it leaves). */
export function useReportCriticalOpen(open: boolean): void {
  const id = useId();
  const report = useContext(CriticalOpenContext);
  useEffect(() => {
    report(id, open);
    return () => report(id, false);
  }, [id, open, report]);
}

/** The shell's side: true while ANY reporter says a critical result is open. */
export function useCriticalOpenRegistry(): [boolean, Report] {
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set());
  const report = useCallback<Report>((id, on) => setOpen((prev) => {
    if (prev.has(id) === on) return prev;
    const next = new Set(prev);
    if (on) next.add(id); else next.delete(id);
    return next;
  }), []);
  return [open.size > 0, report];
}
