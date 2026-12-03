/**
 * Runs in the ENTRY chunk before the router starts (web review r1, Y-12 / SEC-5): a texted patient link
 * `/o#onp_…` is taken out of the address bar at once — even if the patient pages' own chunk then fails to download on a
 * slow phone, the token is not left in the address bar or the history. The same for invite and key-claim links
 * (`/join#oni_…`, `/claim-key#oni_…`, and the old path form `/join/oni_…` — plan WEB B10 web half, SEC-2).
 */
import { scrubLinkAddress } from './pages/public/linkAddress';
import { takeTokenFromFragment } from './patient/linkTokens';

export function bootScrub(): void {
  if (window.location.pathname === '/o' && window.location.hash) takeTokenFromFragment();
  else scrubLinkAddress();
}
