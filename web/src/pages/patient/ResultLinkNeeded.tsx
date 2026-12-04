import { PT } from '../../text/patient';
import { Icon } from '../../ui/Icon';
import { FindLink } from './NewLink';

/**
 * A CHOICE-link session met 403 RESULT_LINK_REQUIRED (backend/app/results/router_patient.py:_result_session): results
 * open only from the RESULT link. Plan WEB C1 (W-9): a new link is offered through `find` with the order's own
 * reference — not `renew`, which sends nothing while this page's own (choice) link still opens
 * (backend/app/orders/self_link.py:renew, `unless_live`). `find` replaces the live link, so this page then closes.
 */
export function ResultLinkNeeded({ shortRef, askAbout }: { shortRef: string; askAbout: string }) {
  return (
    <section aria-labelledby="result-link" className="notice tone-info">
      <Icon name="info" />
      <div>
        <h2 id="result-link">{PT.resultLinkTitle}</h2>
        <p>{PT.resultLinkBody}</p>
        <p>{PT.resultLinkNew}</p>
        <FindLink fixedRef={shortRef} askAbout={askAbout} />
      </div>
    </section>
  );
}
