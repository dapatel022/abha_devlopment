import { TEXT } from '../text/en';
import { usePageTitle } from './usePageTitle';

/** The frame of a page whose content a later task of the plan builds (each lazy area chunk starts with these). */
export function PlannedPage({ title }: { title: string }) {
  usePageTitle(title);
  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title" tabIndex={-1}>{title}</h1>
      <p className="muted">{TEXT.planned}</p>
    </section>
  );
}
