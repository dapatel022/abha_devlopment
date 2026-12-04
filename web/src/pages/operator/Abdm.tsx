/**
 * The operator's ABDM page (plan WEB A24; backend/app/abdm/router_admin.py — every answer a plain dict, typed in
 * src/api/admin-types.ts): the switch, environment, hosts, the CLOCK SKEW alarm (prominent: ABDM refuses mistimed
 * signed messages), request counts and the rows needing a look (re-sent with an Idempotency-Key per request), dropped
 * callbacks by reason, labs' readiness and their ABDM details, the bridge, linked-then-withdrawn (the server lists
 * wrong-patient withdrawals first — rendered in the server's order), declined-after-link, and the wrong-ABHA mark.
 */
import { useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import { apiPath, withQuery } from '../../api/path';
import type { AbdmBridgeChecked, AbdmCallbacks, AbdmDeclinedAfterLink, AbdmLabRow, AbdmLabs, AbdmLinkedThenWithdrawn,
  AbdmRequestRow, AbdmRequests, AbdmRetried, AbdmStatus } from '../../api/admin-types';
import { formatIST } from '../../format/time';
import { OT } from '../../text/operator';
import { WITHDRAWAL_REASON_TEXT } from '../../text/reasons';
import type { WithdrawalReason } from '../../api/types';
import type { ApiError } from '../../api/errors';
import { formatDateOnly } from '../../format/time';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { noImplicitSubmit } from '../../ui/form';
import { Icon } from '../../ui/Icon';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useIntentKey } from '../../ui/intent';
import { useWrite } from '../../ui/useWrite';
import { WrongAbha } from './WrongAbha';

const B = OT.abdm;
const RETRYABLE = new Set(['FAILED', 'NO_ANSWER', 'EXPIRED_THROTTLED']);
/** Calls the route never re-sends (backend/app/abdm/router_admin.py:retry — NEVER_RESENT, and operations.py NO_RETRY:
 *  one-time-code calls). Kept in step with the backend by hand; a refusal is still shown as sent (API-19). */
const NEVER_RESENT = new Set(['ON_DISCOVER', 'ABHA_LOGIN_OTP', 'ABHA_LOGIN_VERIFY', 'ABHA_VERIFY_USER', 'PHR_LOGIN_OTP',
  'PHR_LOGIN_VERIFY']);
const LIST_STATUSES = ['FAILED', 'NO_ANSWER', 'DROPPED_BY_GATE', 'EXPIRED_THROTTLED'] as const;

function Status() {
  const read = useApi<AbdmStatus>((signal) => api('GET', '/api/v1/admin/abdm/status', { signal }), [], { isEmpty: () => false });
  return (
    <StateView result={read}>
      {(s) => (
        <section aria-labelledby="abdm-status">
          {s.clock_skew ? (
            <div role="alert" className="notice tone-critical" data-testid="clock-skew">
              <Icon name="critical" /><p><strong>{B.clockSkew}</strong></p>
            </div>
          ) : null}
          <h2 id="abdm-status">{B.switchTitle}</h2>
          <dl className="facts">
            <dt>{B.switchTitle}</dt><dd data-testid="abdm-switch">{s.enabled ? B.on : B.off}</dd>
            <dt>{B.environment}</dt><dd className="mono">{s.environment}</dd>
          </dl>
          <p data-testid="clock-gap">{B.clockGap(s.host_db_clock_gap_seconds)}</p>
          <p>{B.tokenCheck(s.callback_token_verify)}</p>
          <p>{B.waiting(s.waiting_publications)}</p>
          <h3>{B.hosts}</h3>
          <ul>
            {Object.entries(s.hosts).map(([host, state]) => (
              <li key={host} data-testid={`host-${host}`}>
                <span className="mono">{host}</span>: {state === 'OK' ? <Icon name="check" /> : <Icon name="alert" />} {B.hostStates[state] ?? state}
              </li>
            ))}
          </ul>
          <h3>{B.requests}</h3>
          <ul>{Object.entries(s.requests).map(([st, n]) => <li key={st}>{B.statuses[st] ?? st}: {n}</li>)}</ul>
          <h3>{B.dropped}</h3>
          {Object.keys(s.dropped_last_24h).length === 0 ? <p>{B.droppedNone}</p> : (
            <ul data-testid="dropped">{Object.entries(s.dropped_last_24h).map(([reason, n]) => <li key={reason}><span className="mono">{reason}</span>: {n}</li>)}</ul>
          )}
        </section>
      )}
    </StateView>
  );
}

function RetryButton({ row, onDone, onAlready }: { row: AbdmRequestRow; onDone(): void; onAlready(): void }) {
  // One key per request re-sent: a retry after a time-out reuses it, so the request is never re-sent twice (Y-3).
  const intent = useIntentKey();
  const write = useWrite();
  return (
    <>
      <button type="button" disabled={write.busy} onClick={() => void write.run(async () => {
        try {
          await intent.run({ request: row.id }, (idempotencyKey) => api<AbdmRetried>('POST',
            apiPath`/api/v1/admin/abdm/requests/${row.id}/retry`, { idempotencyKey }));
        } catch (err) {
          if ((err as ApiError).code === 'ALREADY_RETRIED') onAlready();
          throw err;
        }
        onDone();
      })}>{B.retry(row.op)}</button>
      <ErrorNotice error={write.error} />
    </>
  );
}

type RequestLists = Record<(typeof LIST_STATUSES)[number], AbdmRequestRow[]>;

function Requests() {
  const [status, setStatus] = useState<(typeof LIST_STATUSES)[number]>('FAILED');
  const [retried, setRetried] = useState(false);
  // Rows re-sent from this page: their replacement starts QUEUED, which no list shows (API2-26).
  const [resentHere, setResentHere] = useState<ReadonlySet<string>>(new Set());
  const markResent = (id: string) => setResentHere((s) => new Set([...s, id]));
  // Every listed status is read, so a replacement in ANOTHER list (FAILED → NO_ANSWER) still marks its original.
  const read = useApi<RequestLists>(async (signal) => {
    const lists = await Promise.all(LIST_STATUSES.map((st) => api<AbdmRequests>('GET',
      withQuery('/api/v1/admin/abdm/requests', { status: st }), { signal })));
    return Object.fromEntries(LIST_STATUSES.map((st, i) => [st, lists[i]!.items])) as RequestLists;
  }, [status], { isEmpty: (d) => d[status].length === 0 });
  return (
    <section aria-labelledby="abdm-requests">
      <h2 id="abdm-requests">{B.listTitle}</h2>
      <Field label={B.listStatus}>
        {(p) => <select {...p} value={status} onChange={(e) => { setRetried(false); setStatus(e.target.value as typeof status); }}>
          {LIST_STATUSES.map((s) => <option key={s} value={s}>{B.statuses[s]}</option>)}
        </select>}
      </Field>
      {retried ? <p role="status" className="notice tone-ok">{B.retried}</p> : null}
      <StateView result={read} empty={<p>{B.none}</p>}>
        {(lists) => {
          const items = lists[status];
          // A row already re-sent has a newer row naming it (one replacement per row — the route answers ALREADY_RETRIED),
          // in any list, or was re-sent from this page.
          const resent = new Set([...resentHere, ...Object.values(lists).flat().map((r) => r.retry_of_request_id)
            .filter((v): v is string => v !== null)]);
          return (
          <div className="table-wrap"><table>
            <thead><tr><th scope="col">{B.cols.op}</th><th scope="col">{B.cols.status}</th><th scope="col">{B.cols.facility}</th>
              <th scope="col">{B.cols.order}</th><th scope="col">{B.cols.attempts}</th><th scope="col">{B.cols.error}</th>
              <th scope="col">{B.cols.at}</th><th scope="col"><span className="sr-only">{B.retry('')}</span></th></tr></thead>
            <tbody>
              {items.map((r) => (
                <tr key={r.id}>
                  <td className="mono">{r.op}</td>
                  <td>{B.statuses[r.status] ?? r.status}</td>
                  <td className="mono">{r.facility_id ?? ''}</td>
                  <td className="mono">{r.order_id ?? ''}</td>
                  <td>{r.attempts}</td>
                  <td className="mono">{[r.http_status, r.error_code, r.error_action].filter((v) => v !== null).join(' ')}</td>
                  <td>{formatIST(r.created_at)}</td>
                  <td>{!RETRYABLE.has(r.status) ? null
                    : NEVER_RESENT.has(r.op) ? <span className="hint">{B.neverResent}</span>
                      : resent.has(r.id) ? <span className="hint">{B.alreadyResent}</span>
                        : <RetryButton row={r} onDone={() => { markResent(r.id); setRetried(true); read.reload(); }}
                          onAlready={() => markResent(r.id)} />}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
          );
        }}
      </StateView>
    </section>
  );
}

function Callbacks() {
  const [status, setStatus] = useState<'DROPPED' | 'FAILED'>('DROPPED');
  const read = useApi<AbdmCallbacks>((signal) => api('GET', withQuery('/api/v1/admin/abdm/callbacks', { status }), { signal }),
    [status]);
  return (
    <section aria-labelledby="abdm-callbacks">
      <h2 id="abdm-callbacks">{B.callbacks}</h2>
      <Field label={B.listStatus}>
        {(p) => <select {...p} value={status} onChange={(e) => setStatus(e.target.value as typeof status)}>
          <option value="DROPPED">{B.callbackStatus.DROPPED}</option><option value="FAILED">{B.callbackStatus.FAILED}</option>
        </select>}
      </Field>
      <StateView result={read} empty={<p>{B.none}</p>}>
        {(data) => (
          <div className="table-wrap"><table>
            <thead><tr><th scope="col">{B.cbCols.kind}</th><th scope="col">{B.cbCols.status}</th><th scope="col">{B.cbCols.reason}</th>
              <th scope="col">{B.cbCols.at}</th><th scope="col">{B.cbCols.error}</th></tr></thead>
            <tbody>
              {data.items.map((c) => (
                <tr key={c.id}><td className="mono">{c.kind}</td><td>{B.callbackStatus[c.status] ?? c.status}</td>
                  <td className="mono">{c.drop_reason ?? ''}</td><td>{formatIST(c.received_at)}</td><td className="mono">{c.last_error ?? ''}</td></tr>
              ))}
            </tbody>
          </table></div>
        )}
      </StateView>
    </section>
  );
}

function LabProfileForm({ lab, onSaved }: { lab: AbdmLabRow; onSaved(): void }) {
  const [hip, setHip] = useState('');
  const [dpaOn, setDpaOn] = useState('');
  const [dpaRef, setDpaRef] = useState('');
  const [errors, setErrors] = useState<{ hip?: string; dpa?: string }>({});
  const [saved, setSaved] = useState(false);
  const [asking, setAsking] = useState<Record<string, string> | null>(null);
  const write = useWrite();

  function save(e: FormEvent) {
    e.preventDefault();
    const next: { hip?: string; dpa?: string } = {};
    if (hip && !/^[A-Za-z0-9 ]{1,15}$/.test(hip)) next.hip = B.hipNameInvalid;
    if (Boolean(dpaOn) !== Boolean(dpaRef)) next.dpa = B.dpaBoth;
    else if (dpaRef && !/^[A-Za-z0-9._/-]{1,64}$/.test(dpaRef)) next.dpa = B.dpaRefInvalid;
    setErrors(next);
    if (next.hip || next.dpa || (!hip && !dpaOn)) return;
    const body = { ...(hip ? { hip_name: hip } : {}), ...(dpaOn ? { dpa_signed_on: dpaOn, dpa_reference: dpaRef } : {}) };
    // SEC2-4: asks first, naming the lab and what the details do at ABDM.
    write.setError(null);
    setAsking(body);
  }

  function confirm() {
    const body = asking;
    if (!body) return;
    setSaved(false);
    void write.run(async () => {
      await api('PUT', apiPath`/api/v1/admin/abdm/labs/${lab.member_id}`, { body });
      setAsking(null);
      setSaved(true);
      onSaved();
    });
  }

  return (
    <form onSubmit={save} noValidate onKeyDown={noImplicitSubmit} aria-label={`${B.editLab} ${lab.member_id}`}>
      <Field label={B.hipName} hint={B.hipNameHint} error={errors.hip}>
        {(p) => <input {...p} value={hip} maxLength={15} onChange={(e) => setHip(e.target.value)} />}
      </Field>
      <Field label={B.dpaOn} hint={B.dpaHint} error={errors.dpa}>
        {(p) => <input {...p} type="date" value={dpaOn} onChange={(e) => setDpaOn(e.target.value)} />}
      </Field>
      <Field label={B.dpaRef}>
        {(p) => <input {...p} value={dpaRef} className="mono" maxLength={64} onChange={(e) => setDpaRef(e.target.value)} />}
      </Field>
      <button type="submit" disabled={write.busy}>{B.save}</button>
      {saved ? <p role="status">{B.saved}</p> : null}
      {asking ? null : <ErrorNotice error={write.error} />}
      <ConfirmDialog open={asking !== null} title={B.labConfirmTitle} confirmLabel={B.labConfirm} busy={write.busy}
        onConfirm={confirm} onCancel={() => setAsking(null)} error={write.error}>
        <p><strong className="mono">{B.labConfirmLab(lab.member_id, lab.facility_id)}</strong></p>
        <ul className="plain-list">
          {asking?.hip_name ? <li>{B.labConfirmHip(asking.hip_name)}</li> : null}
          {asking?.dpa_signed_on ? <li>{B.labConfirmDpa(formatDateOnly(asking.dpa_signed_on), asking.dpa_reference ?? '')}</li> : null}
        </ul>
        <p>{B.labConfirmEffect}</p>
      </ConfirmDialog>
    </form>
  );
}

function Labs() {
  const read = useApi<AbdmLabs>((signal) => api('GET', '/api/v1/admin/abdm/labs', { signal }), []);
  const [editing, setEditing] = useState<string | null>(null);
  return (
    <section aria-labelledby="abdm-labs">
      <h2 id="abdm-labs">{B.labs}</h2>
      <StateView result={read} empty={<p>{B.none}</p>}>
        {(data) => (
          <ul className="op-list">
            {data.items.map((l) => (
              <li key={l.member_id} data-testid={`lab-${l.member_id}`}>
                <span className="mono">{l.member_id}</span> · <span className="mono">{l.facility_id ?? '—'}</span> ·{' '}
                {l.ready ? <><Icon name="check" /> {B.ready}</> : <><Icon name="alert" /> {B.notReady}: {l.missing.map((m) => B.missing[m] ?? m).join(', ')}</>}
                {l.hfr_id_conflict ? <p className="notice tone-warning"><Icon name="alert" /> {B.hfrConflict(l.hfr_id_conflict.hfr_id, l.hfr_id_conflict.held_by)}</p> : null}
                <button type="button" onClick={() => setEditing(editing === l.member_id ? null : l.member_id)}>{B.editLab}</button>
                {editing === l.member_id ? <LabProfileForm lab={l} onSaved={read.reload} /> : null}
              </li>
            ))}
          </ul>
        )}
      </StateView>
    </section>
  );
}

function Bridge() {
  const [said, setSaid] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const write = useWrite();
  return (
    <section aria-labelledby="abdm-bridge">
      <h2 id="abdm-bridge">{B.bridge}</h2>
      <button type="button" disabled={write.busy} onClick={() => void write.run(async () => {
        const out = await api<AbdmBridgeChecked>('POST', '/api/v1/admin/abdm/bridge/check');
        setSaid(B.bridgeChecked(out.labs_as_hip, out.labs_changed));
      })}>{B.bridgeCheck}</button>{' '}
      <button type="button" disabled={write.busy} onClick={() => { write.setError(null); setAsking(true); }}>{B.bridgeUrl}</button>
      {said ? <p role="status">{said}</p> : null}
      {asking ? null : <ErrorNotice error={write.error} />}
      {/* SEC2-4: the address every lab's ABHA traffic goes to — asked first, naming the effect. */}
      <ConfirmDialog open={asking} title={B.bridgeConfirmTitle} confirmLabel={B.bridgeConfirm} busy={write.busy}
        onConfirm={() => void write.run(async () => {
          await api('POST', '/api/v1/admin/abdm/bridge/url');
          setAsking(false);
          setSaid(B.bridgeUrlQueued);
        })} onCancel={() => setAsking(false)} error={write.error}>
        <p>{B.bridgeConfirmBody}</p>
      </ConfirmDialog>
    </section>
  );
}

function LinkedLists() {
  const withdrawn = useApi<AbdmLinkedThenWithdrawn>((signal) => api('GET', '/api/v1/admin/abdm/linked-then-withdrawn', { signal }), []);
  const declined = useApi<AbdmDeclinedAfterLink>((signal) => api('GET', '/api/v1/admin/abdm/declined-after-link', { signal }), []);
  return (
    <>
      <section aria-labelledby="abdm-withdrawn">
        <h2 id="abdm-withdrawn">{B.linkedWithdrawn}</h2>
        <p className="hint">{B.linkedWithdrawnHint}</p>
        <StateView result={withdrawn} empty={<p>{B.none}</p>}>
          {(data) => (
            <div className="table-wrap"><table data-testid="linked-withdrawn">
              <thead><tr><th scope="col">{B.llCols.order}</th><th scope="col">{B.llCols.lab}</th><th scope="col">{B.llCols.reason}</th><th scope="col">{B.llCols.at}</th></tr></thead>
              <tbody>{data.items.map((r) => (
                <tr key={r.care_context_id}><td className="mono">{r.order_id}</td><td className="mono">{r.lab_id}</td>
                  <td>{r.withdrawal_reason === 'WRONG_PATIENT'
                    ? <strong><Icon name="critical" /> {WITHDRAWAL_REASON_TEXT.WRONG_PATIENT}</strong>
                    : r.withdrawal_reason ? WITHDRAWAL_REASON_TEXT[r.withdrawal_reason as WithdrawalReason] ?? r.withdrawal_reason : ''}</td>
                  <td>{formatIST(r.at)}</td></tr>
              ))}</tbody>
            </table></div>
          )}
        </StateView>
      </section>
      <section aria-labelledby="abdm-declined">
        <h2 id="abdm-declined">{B.declinedAfter}</h2>
        <StateView result={declined} empty={<p>{B.none}</p>}>
          {(data) => (
            <div className="table-wrap"><table data-testid="declined-after-link">
              <thead><tr><th scope="col">{B.llCols.order}</th><th scope="col">{B.llCols.lab}</th><th scope="col">{B.llCols.at}</th></tr></thead>
              <tbody>{data.items.map((r) => (
                <tr key={r.care_context_id}><td className="mono">{r.order_id}</td><td className="mono">{r.lab_id}</td><td>{formatIST(r.at)}</td></tr>
              ))}</tbody>
            </table></div>
          )}
        </StateView>
      </section>
    </>
  );
}

export default function Abdm({ title }: { title: string }) {
  return (
    <PageFrame title={title}>
      <Status />
      <Requests />
      <Callbacks />
      <Labs />
      <Bridge />
      <LinkedLists />
      <WrongAbha />
    </PageFrame>
  );
}
