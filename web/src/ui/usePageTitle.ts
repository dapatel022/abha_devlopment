import { useEffect, useRef } from 'react';
import { useLocation } from 'react-router';
import { TEXT } from '../text/en';

/** Each page names itself in the tab and the history (WCAG 2.4.2): page names only, never patient data (UX-15). */
export function usePageTitle(title: string): void {
  useEffect(() => { document.title = `${title} — ${TEXT.appName}`; }, [title]);
}

/**
 * After a page change, focus moves to the new page's heading (WCAG 2.4.3, UX-15): a screen reader says where the
 * person is. Pages load lazily, so the heading is awaited for a moment. The first page of a visit is left alone.
 */
export function useFocusOnNavigate(): void {
  const { pathname } = useLocation();
  const first = useRef(true);
  useEffect(() => {
    if (first.current) { first.current = false; return undefined; }
    const find = () => document.querySelector<HTMLElement>('main h1');
    const focus = (h: HTMLElement) => {
      if (!h.hasAttribute('tabindex')) h.setAttribute('tabindex', '-1');
      h.focus();
    };
    const now = find();
    if (now) { focus(now); return undefined; }
    const observer = new MutationObserver(() => {
      const h = find();
      if (h) { observer.disconnect(); focus(h); }
    });
    observer.observe(document.body, { childList: true, subtree: true });
    const stop = window.setTimeout(() => observer.disconnect(), 5000);
    return () => { observer.disconnect(); window.clearTimeout(stop); };
  }, [pathname]);
}
