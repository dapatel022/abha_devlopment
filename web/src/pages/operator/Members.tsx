/** All members, filtered by the API's own parameters (plan WEB A22a; GET /api/v1/admin/members). */
import { useState } from 'react';
import { KIND_TEXT, OT, VERIFICATION_TEXT, type Op } from '../../text/operator';
import { Field } from '../../ui/Field';
import { PageFrame } from '../../ui/PageFrame';
import { InviteForm } from './MemberActions';
import { MemberPager } from './ReviewQueue';

const KINDS = Object.keys(KIND_TEXT) as Op['MemberKind'][];
const STATUSES = Object.keys(VERIFICATION_TEXT) as Op['VerificationStatus'][];

export default function Members({ title }: { title: string }) {
  const [kind, setKind] = useState('');
  const [status, setStatus] = useState('');
  const [suspended, setSuspended] = useState(false);
  const [query, setQuery] = useState('');

  function show() {
    const p = new URLSearchParams();
    if (kind) p.set('kind', kind);
    if (status) p.set('verification_status', status);
    if (suspended) p.set('suspended', 'true');
    setQuery(p.toString());
  }

  return (
    <PageFrame title={title}>
      {/* implicit-submit: allowed — filters that only read the members list (nothing is written) */}
      <form className="filters" onSubmit={(e) => { e.preventDefault(); show(); }}>
        <Field label={OT.members.filterKind}>
          {(p) => (
            <select {...p} value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="">{OT.members.any}</option>
              {KINDS.map((k) => <option key={k} value={k}>{KIND_TEXT[k]}</option>)}
            </select>
          )}
        </Field>
        <Field label={OT.members.filterStatus}>
          {(p) => (
            <select {...p} value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">{OT.members.any}</option>
              {STATUSES.map((s) => <option key={s} value={s}>{VERIFICATION_TEXT[s]}</option>)}
            </select>
          )}
        </Field>
        <label><input type="checkbox" checked={suspended} onChange={(e) => setSuspended(e.target.checked)} /> {OT.members.filterSuspended}</label>
        <button type="submit">{OT.members.show}</button>
      </form>
      <MemberPager key={query} query={query} empty={OT.members.none} label={title} />
      <InviteForm />
    </PageFrame>
  );
}
