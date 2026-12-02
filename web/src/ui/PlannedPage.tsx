import { TEXT } from '../text/en';

/** The frame of a page whose content a later task of the plan builds (each lazy area chunk starts with these). */
export function PlannedPage({ title }: { title: string }) {
  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title">{title}</h1>
      <p className="muted">{TEXT.planned}</p>
    </section>
  );
}
