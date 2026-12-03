import { PT } from '../../text/patient';
import { Icon } from '../../ui/Icon';

/**
 * A CHOICE-link session met 403 RESULT_LINK_REQUIRED (backend/app/results/router_patient.py:_result_session): results
 * open only from the RESULT link. "Text me a new link" is added by task C1 (needs B1b).
 */
export function ResultLinkNeeded() {
  return (
    <section aria-labelledby="result-link" className="notice tone-info">
      <Icon name="info" />
      <div>
        <h2 id="result-link">{PT.resultLinkTitle}</h2>
        <p>{PT.resultLinkBody}</p>
      </div>
    </section>
  );
}
