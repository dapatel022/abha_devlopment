import { TEXT } from '../text/en';
import { Icon } from './Icon';

/**
 * What a person sees when a page crashes or its code cannot be downloaded (web review r1, Y-12 / SEC-5 / UX-14): plain
 * words, "Try again" (reloads the page — a failed chunk download is fetched again) and "Go back". Never the error's
 * message or stack, and nothing is written to the console (App passes `onError` to the router; main.tsx passes no-op
 * handlers to React's root). Used as the `errorElement` of every route.
 */
export function RouteErrorBody() {
  return (
    <section aria-labelledby="route-error-title">
      <h1 id="route-error-title" tabIndex={-1}>{TEXT.routeError.title}</h1>
      <div role="alert" className="notice tone-warning"><Icon name="alert" /><p>{TEXT.routeError.body}</p></div>
      <p className="actions">
        <button type="button" className="primary" onClick={() => window.location.reload()}>{TEXT.routeError.retry}</button>
        <button type="button" onClick={() => window.history.back()}>{TEXT.routeError.back}</button>
      </p>
    </section>
  );
}

/** For a route with no shell around it (the patient pages, the public links, the layout itself). */
export function RouteError() {
  return <main id="main" tabIndex={-1}><RouteErrorBody /></main>;
}
