/**
 * The operator's text-status lists (plan WEB C4; backend B6 — `GET /api/v1/admin/texts/phone-status` and
 * `GET /api/v1/admin/texts/cancelled-orders?days=1..90`, backend/app/messaging/status.py, each read audited
 * `texts.status_viewed`): the held-text rows the morning summary could not read and those under a key this server
 * does not have come FIRST (an alert), then the routine texts held per sender, clinic and phone digest (digest starts,
 * ids, dates and counts only — never a phone, a name or a text), then the links patients asked for themselves per
 * sender and India day (web review r2, Z-13 (c) — counts only; round 3, AA-8 / API3-7: per clinic too with the "find"
 * count, then "find" per lab and the phones swept across senders — masks and counts only), then the orders cancelled
 * before any lab acted.
 * Read on open, on Refresh and on a change of the days; never polled.
 */
import { useState } from 'react';
import { Link } from 'react-router';
import { api } from '../../api/client';
import { withQuery } from '../../api/path';
import { formatDateOnly } from '../../format/time';
import { OT, type Op } from '../../text/operator';
import { TEXT } from '../../text/en';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';

const X = OT.texts;
/** An unreadable held-text row is marked like a critical row (backend status.py:_hold_state). */
const UNREADABLE = 'unreadable';
const rowClass = (state: string) => (state === UNREADABLE ? 'row-critical' : undefined);
const DAYS = [1, 7, 30, 90] as const;

function MemberLink({ id }: { id: string | null }) {
  if (!id) return <span className="muted">—</span>;
  return <Link className="mono" to={`/operator/members/${id}`}>{id}</Link>;
}

function Held() {
  const read = useApi<Op['PhoneTextStatus']>((signal) => api('GET', '/api/v1/admin/texts/phone-status', { signal }), [],
    { isEmpty: () => false });
  return (
    <section aria-labelledby="held-title">
      <p><button type="button" onClick={read.reload}>{TEXT.orders.refresh}</button></p>
      <StateView result={read}>
        {(d) => (
          <>
            {d.unreadable > 0 || d.key_not_available > 0 ? (
              <div role="alert" className="notice tone-critical">
                <Icon name="critical" />
                <div>
                  {d.unreadable > 0 ? <p><strong>{X.unreadable(d.unreadable)}</strong></p> : null}
                  {d.key_not_available > 0 ? <p><strong>{X.keyMissing(d.key_not_available)}</strong></p> : null}
                  <p>{X.unreadableHint}</p>
                </div>
              </div>
            ) : <p className="notice tone-ok"><Icon name="check" /> {X.allReadable}</p>}
            <h2 id="held-title">{X.heldTitle}</h2>
            {d.rows.length === 0 ? <p>{X.noHeld}</p> : (
              <div className="table-wrap"><table aria-labelledby="held-title">
                <thead><tr>{Object.values(X.hCols).map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
                <tbody>
                  {d.rows.map((r) => (
                    <tr key={`${r.phone_digest}-${r.sender_member_id ?? ''}-${r.clinic_member_id ?? ''}-${r.held_on}`}
                      className={rowClass(r.state)}>
                      <td className="mono">{r.phone_digest}</td><td><MemberLink id={r.sender_member_id} /></td>
                      <td><MemberLink id={r.clinic_member_id} /></td><td>{formatDateOnly(r.held_on)}</td>
                      <td>{r.held_count}</td><td>{X.states[r.state] ?? r.state}</td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            )}
            <h2 id="self-title">{X.selfTitle}</h2>
            <p className="hint">{X.selfHint}</p>
            {d.self_links.length === 0 ? <p>{X.noSelf}</p> : (
              <div className="table-wrap"><table aria-labelledby="self-title">
                <thead><tr>{Object.values(X.selfCols).map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
                <tbody>
                  {d.self_links.map((r) => (
                    <tr key={`${r.sender_member_id}-${r.clinic_member_id ?? ''}-${r.india_day}`}>
                      <td><MemberLink id={r.sender_member_id} /></td><td><MemberLink id={r.clinic_member_id} /></td>
                      <td>{formatDateOnly(r.india_day)}</td><td>{r.self_links}</td><td>{r.found}</td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            )}
            <h2 id="self-labs-title">{X.labsTitle}</h2>
            <p className="hint">{X.labsHint}</p>
            {d.self_link_labs.length === 0 ? <p>{X.noLabs}</p> : (
              <div className="table-wrap"><table aria-labelledby="self-labs-title">
                <thead><tr>{Object.values(X.labsCols).map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
                <tbody>
                  {d.self_link_labs.map((r) => (
                    <tr key={`${r.lab_member_id}-${r.india_day}`}>
                      <td><MemberLink id={r.lab_member_id} /></td><td>{formatDateOnly(r.india_day)}</td><td>{r.found}</td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            )}
            <h2 id="self-phones-title">{X.phonesTitle}</h2>
            <p className="hint">{X.phonesHint}</p>
            {d.self_link_phones.length === 0 ? <p>{X.noPhones}</p> : (
              <div className="table-wrap"><table aria-labelledby="self-phones-title">
                <thead><tr>{Object.values(X.phonesCols).map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
                <tbody>
                  {d.self_link_phones.map((r, i) => (
                    // Two phones may share a mask: the row's place keeps them apart.
                    <tr key={`${r.phone_mask}-${r.india_day}-${i}`}>
                      <td className="mono">{r.phone_mask}</td><td>{formatDateOnly(r.india_day)}</td><td>{r.self_links}</td>
                      <td>{r.senders}</td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            )}
          </>
        )}
      </StateView>
    </section>
  );
}

function Cancelled() {
  const [days, setDays] = useState<number>(7);
  const read = useApi<Op['CancelledOrderStatus']>((signal) => api('GET',
    withQuery('/api/v1/admin/texts/cancelled-orders', { days }), { signal }), [days], { isEmpty: () => false });
  return (
    <section aria-labelledby="cancelled-title">
      <h2 id="cancelled-title">{X.cancelledTitle}</h2>
      <p className="hint">{X.cancelledHint}</p>
      <Field label={X.days}>
        {(p) => (
          <select {...p} value={String(days)} onChange={(e) => setDays(Number(e.target.value))}>
            {DAYS.map((n) => <option key={n} value={String(n)}>{X.daysOption(n)}</option>)}
          </select>
        )}
      </Field>
      <StateView result={read}>
        {(d) => (
          <>
            <p role="status">{X.cancelledFor(d.days)}</p>
            {d.rows.length === 0 ? <p>{X.noCancelled}</p> : (
              <div className="table-wrap"><table aria-labelledby="cancelled-title">
                <thead><tr>{Object.values(X.cCols).map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
                <tbody>
                  {d.rows.map((r) => (
                    <tr key={`${r.sender_member_id}-${r.phone_digest}`}>
                      <td><MemberLink id={r.sender_member_id} /></td><td className="mono">{r.phone_digest}</td>
                      <td>{r.cancelled}</td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            )}
          </>
        )}
      </StateView>
    </section>
  );
}

export default function Texts({ title }: { title: string }) {
  return (
    <PageFrame title={title}>
      <p className="hint">{X.audited}</p>
      <Held />
      <Cancelled />
    </PageFrame>
  );
}
