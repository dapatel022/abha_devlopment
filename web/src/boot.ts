/**
 * Runs in the ENTRY chunk before the router starts (web review r1, Y-12 / SEC-5): a texted patient link
 * `/o#onp_…` is taken out of the address bar at once — even if the patient pages' own chunk then fails to download on a
 * slow phone, the token is not left in the address bar or the history.
 */
import { takeTokenFromFragment } from './patient/linkTokens';

export function bootScrub(): void {
  if (window.location.pathname === '/o' && window.location.hash) takeTokenFromFragment();
}
