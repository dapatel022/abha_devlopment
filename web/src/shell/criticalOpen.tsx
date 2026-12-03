/**
 * Whether the page on screen shows an unacknowledged critical result (web review r1, UX-27): the idle warning then says
 * that the network keeps escalating it on its own after a sign-out. A page reports it; the shell passes it to the
 * idle warning.
 */
import { createContext, useContext, useEffect } from 'react';

export const CriticalOpenContext = createContext<(open: boolean) => void>(() => undefined);

/** A page says whether it shows an unacknowledged critical result (cleared when it leaves). */
export function useReportCriticalOpen(open: boolean): void {
  const report = useContext(CriticalOpenContext);
  useEffect(() => {
    report(open);
    return () => report(false);
  }, [open, report]);
}
