/**
 * The operator's review queue (plan WEB A22a; GET /api/v1/admin/members — backend/app/members/router.py:list_members,
 * service.list_members). Two lists: members waiting for a FIRST decision (`awaiting_verification=true`) and approved
 * members with anything waiting (`needs_review=true`: a re-verification or a held change). The route pages by a
 * cursor: "More" sends `after=<next_after>` — there is no offset.
 */
import { useState } from 'react';
import { Link } from 'react-router';
import { api } from '../../api/client';
import { withQuery } from '../../api/path';
import { formatIST } from '../../format/time';
import { KIND_TEXT, OT, VERIFICATION_TEXT, type Op } from '../../text/operator';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';

type Page = Op['MemberPage'];
type Row = Op['MemberOut'];

/** One cursor-paged member list. Pages are kept in the order the server sent them (the server orders by join time). */
export function MemberPager({ query, empty, label }: { query: string; empty: string; label: string }) {
  const [after, setAfter] = useState<string | null>(null);
  const [earlier, setEarlier] = useState<Row[]>([]);
  const page = useApi<Page>((signal) => api<Page>('GET', withQuery('/api/v1/admin/members',
    { ...Object.fromEntries(new URLSearchParams(query)), after }), { signal }), [query, after],
  { isEmpty: (d) => d.items.length === 0 && earlier.length === 0 });
  return (
    <StateView result={page} empty={<p>{empty}</p>}>
      {(data) => (
        <>
          <div className="table-wrap"><table>
            <caption className="sr-only">{label}</caption>
            <thead>
              <tr><th scope="col">{OT.members.columns.name}</th><th scope="col">{OT.members.columns.kind}</th>
                <th scope="col">{OT.members.columns.status}</th><th scope="col">{OT.members.columns.suspended}</th>
                <th scope="col">{OT.members.columns.created}</th></tr>
            </thead>
            <tbody>
              {[...earlier, ...data.items].map((m) => (
                <tr key={m.id}>
                  <td><Link to={`/operator/members/${m.id}`} dir="auto">{m.legal_name}</Link></td>
                  <td>{KIND_TEXT[m.kind]}</td>
                  <td>{VERIFICATION_TEXT[m.verification_status]}</td>
                  <td>{m.suspended ? OT.members.yes : OT.members.no}</td>
                  <td>{formatIST(m.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
          {data.next_after ? (
            <button type="button" onClick={() => { setEarlier((e) => [...e, ...data.items]); setAfter(data.next_after); }}>
              {OT.review.more}
            </button>
          ) : null}
        </>
      )}
    </StateView>
  );
}

export default function ReviewQueue({ title }: { title: string }) {
  return (
    <PageFrame title={title}>
      <h2>{OT.review.awaiting}</h2>
      <p className="hint">{OT.review.awaitingHint}</p>
      <MemberPager query="awaiting_verification=true" empty={OT.review.none} label={OT.review.awaiting} />
      <h2>{OT.review.changes}</h2>
      <p className="hint">{OT.review.changesHint}</p>
      <MemberPager query="needs_review=true" empty={OT.review.none} label={OT.review.changes} />
    </PageFrame>
  );
}
