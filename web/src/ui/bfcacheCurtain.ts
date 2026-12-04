/**
 * Web review r3 (AA-6, SEC3-1): a page that goes into the back/forward cache is frozen RIGHT AFTER `pagehide` — a React
 * state update queued there is never drawn, so the cached page keeps whatever it showed (a key, a patient's values).
 * The curtain hides the whole document SYNCHRONOUSLY in `pagehide` (persisted) and shows it again on `pageshow`
 * (persisted) only after two animation frames, when the area's own restore rule has re-rendered the page. A plain
 * reload or close (`persisted` false) changes nothing. Used by the public link pages, the dashboard and the patient area.
 */
import { useEffect } from 'react';

function persisted(e: Event): boolean {
  return Boolean((e as PageTransitionEvent).persisted);
}

export function hideForTheCache(): void {
  document.documentElement.style.visibility = 'hidden';
}

export function useBfcacheCurtain(): void {
  useEffect(() => {
    const onHide = (e: Event) => { if (persisted(e)) hideForTheCache(); };
    const onShow = (e: Event) => {
      if (!persisted(e)) return;
      requestAnimationFrame(() => requestAnimationFrame(() => { document.documentElement.style.visibility = ''; }));
    };
    window.addEventListener('pagehide', onHide);
    window.addEventListener('pageshow', onShow);
    return () => {
      window.removeEventListener('pagehide', onHide);
      window.removeEventListener('pageshow', onShow);
    };
  }, []);
}
