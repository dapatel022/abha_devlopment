/**
 * The DHIS (Digital Health Incentive Scheme) report for one month (plan WEB A25a; GET /api/v1/admin/billing/dhis?month=
 * — backend/app/billing/dhis.py; NHA Corrigendum 7). The rate category, whether the scheme ran that month, the network's
 * conditions, the claim window, and each lab's counts. The API's `note` is shown as sent.
 */
import { useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { api } from '../../api/client';
import { withQuery } from '../../api/path';
import { formatPaise } from '../../format/money';
import { OT, type Op } from '../../text/operator';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { monthText } from './BillingDocuments';

const D = OT.dhis;
const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;

function Report({ month }: { month: string }) {
  const read = useApi<Op['DhisOut']>((signal) => api('GET', withQuery('/api/v1/admin/billing/dhis', { month }), { signal }), [month],
    { isEmpty: () => false });
  return (
    <StateView result={read}>
      {(d) => (
        <section aria-labelledby="dhis-month">
          <h2 id="dhis-month">{monthText(d.billing_month)}</h2>
          {d.past_claim_window ? <div role="alert" className="notice tone-warning" data-testid="past-window"><Icon name="alert" /><p>{D.pastWindow}</p></div> : null}
          <p data-testid="scheme" className={d.scheme_active ? 'notice tone-info' : 'notice tone-warning'}>{D.scheme(d.scheme_active)}</p>
          <dl className="facts">
            <dt>{D.category}</dt><dd className="mono">{d.rate_category}</dd>
            <dt>{D.network}</dt>
            <dd>{d.network_eligible ? D.eligible : D.notEligible} · {D.counted(d.network_counted)} · {D.facilities(d.network_facilities)}
              {' · '}{D.amount}: {d.network_amount_paise === null ? D.noAmount : formatPaise(d.network_amount_paise)}</dd>
          </dl>
          {d.note ? <p className="notice tone-info" data-testid="dhis-note">{d.note}</p> : null}
          <h3>{D.conditions}</h3>
          <ul data-testid="conditions">{d.network_conditions.map((c) => <li key={c}>{c}</li>)}</ul>
          <h3>{D.labs}</h3>
          <div className="table-wrap"><table>
            <thead><tr>{[D.lCols.lab, D.lCols.hfr, D.lCols.published, D.lCols.counted, D.lCols.eligible, D.lCols.amount]
              .map((h) => <th key={h} scope="col">{h}</th>)}</tr></thead>
            <tbody>{d.labs.map((l) => (
              <tr key={l.lab_id}><td><Link className="mono" to={`/operator/billing/labs/${l.lab_id}`}>{l.lab_id}</Link></td>
                <td className="mono">{l.hfr_id ?? '—'}</td><td>{l.published}</td><td>{l.counted}</td>
                <td>{l.eligible ? D.eligible : D.notEligible}</td><td>{l.amount_paise === null ? D.noAmount : formatPaise(l.amount_paise)}</td></tr>
            ))}</tbody>
          </table></div>
        </section>
      )}
    </StateView>
  );
}

export default function Dhis({ title }: { title: string }) {
  const [month, setMonth] = useState('');
  const [shown, setShown] = useState<string | null>(null);
  return (
    <PageFrame title={title}>
      {/* implicit-submit: allowed — one month field that only shows a read-only report */}
      <form onSubmit={(e: FormEvent) => { e.preventDefault(); if (MONTH.test(month)) setShown(month); }}>
        <Field label={D.month} required>{(p) => <input {...p} type="month" value={month} onChange={(e) => setMonth(e.target.value)} />}</Field>
        <button type="submit" disabled={!MONTH.test(month)}>{D.show}</button>
      </form>
      {shown ? <Report month={shown} /> : null}
    </PageFrame>
  );
}
