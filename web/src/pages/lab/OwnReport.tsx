/**
 * One of the lab's OWN reports by its id (`/lab/reports/:id`; plan WEB A17; GET /api/v1/lab/reports/{rid} — ruling
 * F-4): whole, withdrawn or not, also after the order moved to another lab or was closed. Its PDF through
 * POST /lab/reports/{rid}/download-link. The read never touches the clinic's flags (record_own_report_view). A form on
 * the page opens another report by its id (checked as a UUID before any request).
 */
import { useState, type FormEvent } from 'react';
import { useNavigate, useParams } from 'react-router';
import { api } from '../../api/client';
import { apiPath, isUuid } from '../../api/path';
import type { Schemas } from '../../api/types';
import { useSession } from '../../auth/SessionProvider';
import { LT } from '../../text/lab';
import { Field } from '../../ui/Field';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { LabReportView } from './LabReportView';

const R = LT.reports;

export function FindReport() {
  const navigate = useNavigate();
  const [text, setText] = useState('');
  const [error, setError] = useState<string | null>(null);
  function submit(e: FormEvent) {
    e.preventDefault();
    const id = text.trim().toLowerCase();
    if (!isUuid(id)) { setError(R.findInvalid); return; }
    setError(null);
    navigate(`/lab/reports/${id}`);
  }
  return (
    // implicit-submit: allowed — one search field (a report id); Enter opens the report, nothing is written
    <form noValidate onSubmit={submit} aria-labelledby="find-report">
      <h2 id="find-report">{R.findTitle}</h2>
      <Field label={R.findLabel} hint={R.findHint} error={error}>
        {(p) => <input {...p} className="mono" value={text} onChange={(e) => setText(e.target.value)} />}
      </Field>
      <button type="submit">{R.findButton}</button>
    </form>
  );
}

export default function OwnReport({ title }: { title: string }) {
  const { id = '' } = useParams<{ id: string }>();
  const valid = isUuid(id);
  const { membership } = useSession();
  const read = useApi<Schemas['ReportOut'] | null>((signal) => (valid
    ? api<Schemas['ReportOut']>('GET', apiPath`/api/v1/lab/reports/${id}`, { signal }) : Promise.resolve(null)), [id],
  { isEmpty: (d) => d === null });
  return (
    <PageFrame title={title}>
      <p className="hint">{R.ownExplain}</p>
      <StateView result={read} errorText={{ not_found: R.notYours }} empty={<p>{R.notYours}</p>}>
        {(r) => (r ? <LabReportView report={r} ownLabId={membership?.member_id ?? ''} orderId={null} testNames={{}} /> : null)}
      </StateView>
      <FindReport />
    </PageFrame>
  );
}
