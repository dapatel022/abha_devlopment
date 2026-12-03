/**
 * The lab's ABHA readiness (plan WEB A18; GET /api/v1/lab/abdm/readiness — backend/app/abdm/router_lab.py, read-only;
 * the inputs are the operator's). The server's `explanations` are the lab's words and are shown exactly as sent; the
 * codes are never shown in their place.
 */
import { api } from '../../api/client';
import type { LabAbhaReadiness } from '../../api/lab-types';
import { LT } from '../../text/lab';
import { Icon } from '../../ui/Icon';
import { IndiaTime } from '../../ui/IndiaTime';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';

const T = LT.abha;

export default function AbhaReadiness({ title }: { title: string }) {
  const read = useApi<LabAbhaReadiness>((signal) => api('GET', '/api/v1/lab/abdm/readiness', { signal }), [],
    { isEmpty: () => false });
  return (
    <PageFrame title={title}>
      <p>{T.explain}</p>
      <StateView result={read}>
        {(r) => (
          <>
            {!r.abdm_enabled ? <p className="notice tone-info"><Icon name="info" /> {T.off}</p> : null}
            {r.ready ? <p className="notice tone-ok"><Icon name="check" /> {T.ready}</p> : (
              <div className="notice tone-warning">
                <Icon name="alert" />
                <div>
                  <p>{T.notReady}</p>
                  <ul>{r.explanations.map((e) => <li key={e}>{e}</li>)}</ul>
                </div>
              </div>
            )}
            <p>{r.hip_name ? T.hipName(r.hip_name) : T.noHipName}</p>
            {r.bridge_missing_since ? <p>{T.bridgeMissing} <IndiaTime iso={r.bridge_missing_since} /></p> : null}
            <p>{r.linked_records_served ? T.served : T.notServed}</p>
          </>
        )}
      </StateView>
    </PageFrame>
  );
}
