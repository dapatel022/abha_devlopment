/**
 * The order's results for a clinic person (plan WEB A12 → A13). Collapsed behind ONE explicit press: a clinic person's
 * results read is their REVIEW (backend/app/results/service.py record_results_view → mark_reviewed, ruling E-7) — it
 * clears the clinic's flags for everyone, so it is never read on open, on focus, on a timer or by a poll (W-1).
 */
import { useState } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { formatClockIST } from '../../format/time';
import { CO } from '../../text/clinicOrder';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { ResultValue } from '../../ui/ResultValue';
import { useWrite } from '../../ui/useWrite';

const R = CO.results;

export function ResultsPanel({ orderId }: { orderId: string }) {
  const [shown, setShown] = useState<{ data: Schemas['ResultsOut']; at: string } | null>(null);
  const write = useWrite();
  function read() {
    void write.run(async () => {
      const data = await api<Schemas['ResultsOut']>('GET', apiPath`/api/v1/orders/${orderId}/results`);
      setShown({ data, at: new Date().toISOString() });
    });
  }
  return (
    <section aria-labelledby="results-title">
      <h2 id="results-title">{R.title}</h2>
      {!shown ? (
        <>
          <p className="hint">{R.showHint}</p>
          <button type="button" className="primary" disabled={write.busy} onClick={read}>{R.show}</button>
        </>
      ) : (
        <>
          <p className="muted">{R.asOf(formatClockIST(shown.at))}</p>
          {shown.data.reports.length === 0 ? <p>{R.none}</p> : shown.data.reports.map((r) => (
            <article key={r.id} className="report">
              <h3>{R.current(r.version)}</h3>
              <div className="values">{r.values.map((v, i) => <ResultValue key={`${v.test_code}-${i}`} value={v} />)}</div>
            </article>
          ))}
        </>
      )}
      <ErrorNotice error={write.error} />
    </section>
  );
}
