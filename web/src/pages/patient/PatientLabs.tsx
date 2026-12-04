/**
 * The patient's lab list (plan WEB A20; GET /api/v1/patient/order/labs — backend/app/orders/router_patient.py). Rows
 * are rendered EXACTLY in the server's order (W-8, design §5): the only re-ordering is the server's
 * `sort=distance|price`; this file never sorts, filters, slices or de-duplicates rows (scripts/check-safety.mjs). There
 * are no doctor marks on the patient's list. A name search only narrows the list, within the radius.
 */
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api, type ApiPath } from '../../api/client';
import { withQuery } from '../../api/path';
import type { Schemas } from '../../api/types';
import { formatPaise } from '../../format/money';
import { PT } from '../../text/patient';
import { Badge } from '../../ui/Badge';
import { scriptLang } from '../../ui/PersonName';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { asApiError, useWrite } from '../../ui/useWrite';
import { isStale, patientMessage } from './patientErrors';

type LabList = Schemas['PatientLabList'];
type LabItem = Schemas['PatientListItem'];
const LIMIT = 20;

type Where = { pincode: string } | { lat: number; lon: number };
interface Query { where: Where; name: string; sort: 'distance' | 'price'; offset: number }

/**
 * A position leaves the phone rounded to 2 decimals (about 1 km — web review r1, Y-14 / SEC-3): nearest-lab ordering
 * needs nothing finer, and the request line (with its query) may be kept in a proxy's access log.
 */
export function roundedPlace(deg: number): string {
  return deg.toFixed(2);
}

function urlFor(q: Query): ApiPath {
  const where = 'pincode' in q.where ? { pincode: q.where.pincode }
    : { lat: roundedPlace(q.where.lat), lon: roundedPlace(q.where.lon) };
  return withQuery('/api/v1/patient/order/labs', { ...where, name: q.name || undefined, sort: q.sort, limit: LIMIT,
    offset: q.offset });
}

/** Opening hours as the API sends them ({day, opens, closes}); unknown shapes are shown as nothing. */
export function hoursText(slots: ReadonlyArray<Record<string, unknown>>): string {
  const parts = slots.map((h) => {
    const day = typeof h.day === 'string' ? (PT.days[h.day] ?? h.day) : '';
    return typeof h.opens === 'string' && typeof h.closes === 'string' ? `${day} ${h.opens}–${h.closes}` : '';
  });
  const shown = parts.join(', ').replace(/(, )+/g, ', ').replace(/^, |, $/g, '');
  return shown || PT.noHours;
}

function price(p: Record<string, unknown>): { code: string; paise: number } | null {
  return typeof p.code === 'string' && typeof p.price_paise === 'number' ? { code: p.code, paise: p.price_paise } : null;
}

function LabRow({ lab, names, onChoose, busy }: {
  lab: LabItem; names: ReadonlyMap<string, string>; onChoose(): void; busy: boolean;
}) {
  return (
    <li className="lab-row">
      <h3 className="lab-name" data-testid="lab-name" dir="auto" lang={scriptLang(lab.name)}>{lab.name}</h3>
      {/* The two neutral facts the patient chooses by, set apart in words (UX-5). */}
      <p className="lab-facts">
        <span className="lab-distance">{PT.km(lab.distance_km)}</span>{PT.factSeparator}
        <span className="lab-total">{PT.total}: <strong>{formatPaise(lab.total_price_paise)}</strong></span>
      </p>
      {lab.accredited ? <p><Badge text={{ label: PT.accredited, icon: 'check', tone: 'ok' }} /></p> : null}
      <ul className="lab-prices">
        {lab.prices.map((raw, i) => {
          const p = price(raw);
          return p ? <li key={p.code}><span dir="auto">{names.get(p.code) ?? p.code}</span> {formatPaise(p.paise)}</li>
            : <li key={`x${i}`} />;
        })}
      </ul>
      <p className="muted">
        <span dir="auto">{[lab.address.line1, lab.address.city, lab.address.pincode].map((v) => v ?? '').join(', ')}</span>
        {' · '}{PT.hours}: {hoursText(lab.opening_hours)}
      </p>
      <button type="button" className="primary" disabled={busy} onClick={onChoose}>{PT.choose(lab.name)}</button>
    </li>
  );
}

export function PatientLabs({ tests, onChosen, onStale, canDecideLater = false }: {
  tests: ReadonlyArray<{ code: string; name: string }>; onChosen(order: Schemas['PatientOrderOut']): void;
  /** The order changed under the page (409): read it again; the dialog keeps saying why (API-26). */
  onStale?: () => Promise<void> | void;
  /** Whether "decide at the lab" is offered on this order — the empty list names only what the page has (API-28). */
  canDecideLater?: boolean;
}) {
  const [pincode, setPincode] = useState('');
  const [name, setName] = useState('');
  const [sort, setSort] = useState<'distance' | 'price'>('distance');
  const [pinError, setPinError] = useState<string | null>(null);
  const [locNote, setLocNote] = useState<string | null>(null);
  const [query, setQuery] = useState<Query | null>(null);
  const [pick, setPick] = useState<LabItem | null>(null);
  const write = useWrite();
  const countRef = useRef<HTMLParagraphElement>(null);
  const [movedTo, setMovedTo] = useState<number | null>(null);
  const names = new Map(tests.map((t) => [t.code, t.name]));

  const list = useApi<LabList | null>((signal) => (query ? api<LabList>('GET', urlFor(query), { auth: 'patient', signal })
    : Promise.resolve(null)), [query], { isEmpty: (d) => d !== null && d.items.length === 0 });

  function onShow(e?: FormEvent) {
    e?.preventDefault();
    if (!/^[1-9]\d{5}$/.test(pincode.trim())) { setPinError(PT.pincodeInvalid); return; }
    setPinError(null);
    setLocNote(null);
    setQuery({ where: { pincode: pincode.trim() }, name: name.trim(), sort, offset: 0 });
  }

  function fromMyLocation() {
    if (!('geolocation' in navigator)) { setLocNote(PT.locationFailed); return; }
    navigator.geolocation.getCurrentPosition((pos) => {
      setLocNote(PT.locationUsed);
      setPinError(null);
      setQuery({ where: { lat: pos.coords.latitude, lon: pos.coords.longitude }, name: name.trim(), sort, offset: 0 });
    }, () => setLocNote(PT.locationFailed), { timeout: 15_000, maximumAge: 300_000 });
  }

  function onSort(next: 'distance' | 'price') {
    setSort(next);
    if (query) setQuery({ ...query, sort: next, offset: 0 });
  }

  function choose() {
    const lab = pick;
    if (!lab) return;
    void write.run(async () => {
      try {
        const out = await api<Schemas['PatientOrderOut']>('POST', '/api/v1/patient/order/choose',
          { auth: 'patient', body: { lab_id: lab.lab_id } });
        setPick(null);
        onChosen(out);
      } catch (e) {
        if (isStale(asApiError(e))) await Promise.resolve(onStale?.()).catch(() => undefined);
        throw e;
      }
    });
  }

  /** "More labs" / "Previous labs": the next page is read, and focus moves to its count (not left at the bottom). */
  function page(offset: number) {
    if (!query) return;
    setMovedTo(offset);
    setQuery({ ...query, offset });
  }
  useEffect(() => {
    if (movedTo !== null && list.state === 'ready' && list.data?.offset === movedTo) {
      countRef.current?.focus();
      setMovedTo(null);
    }
  }, [movedTo, list.state, list.data]);

  return (
    <div className="lab-picker">
      {/* implicit-submit: allowed — a search: Enter shows the lab list; choosing a lab asks first */}
      <form className="lab-search" onSubmit={onShow} noValidate>
        <Field label={PT.pincode} hint={PT.pincodeHint} required error={pinError}>
          {(p) => <input {...p} inputMode="numeric" autoComplete="postal-code" value={pincode}
            onChange={(e) => setPincode(e.target.value)} />}
        </Field>
        <button type="button" onClick={fromMyLocation}>{PT.useLocation}</button>
        <p className="hint">{PT.locationApproximate}</p>
        {locNote ? <p role="status" className="hint">{locNote}</p> : null}
        <Field label={PT.name} hint={PT.nameHint}>
          {(p) => <input {...p} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}
        </Field>
        <fieldset className="inline">
          <legend>{PT.order}</legend>
          <label><input type="radio" name="lab-sort" checked={sort === 'distance'} onChange={() => onSort('distance')} /> {PT.nearest}</label>
          <label><input type="radio" name="lab-sort" checked={sort === 'price'} onChange={() => onSort('price')} /> {PT.cheapest}</label>
        </fieldset>
        <button type="submit">{PT.show}</button>
      </form>
      {query ? (
        <StateView result={list} empty={<p>{canDecideLater ? PT.noneDecideLater : PT.none}</p>}>
          {(data) => (data ? (
            <section aria-label={PT.labsFound}>
              {data.location_approximate ? <p className="notice tone-info">{PT.approximate}</p> : null}
              {data.name_search_within_radius ? <p className="hint">{PT.nameWithin(data.radius_km)}</p> : null}
              <ul className="lab-list">
                {data.items.map((lab) => (
                  <LabRow key={lab.lab_id} lab={lab} names={names} busy={write.busy}
                    onChoose={() => { write.setError(null); setPick(lab); }} />
                ))}
              </ul>
              <nav className="pager" aria-label={PT.pagesOfLabs}>
                <p ref={countRef} tabIndex={-1}>{PT.count(data.total, data.offset + 1, data.offset + data.items.length)}</p>
                <button type="button" disabled={data.offset === 0}
                  onClick={() => page(Math.max(0, query.offset - LIMIT))}>{PT.previous}</button>
                <button type="button" disabled={data.offset + data.items.length >= data.total}
                  onClick={() => page(query.offset + LIMIT)}>{PT.next}</button>
              </nav>
            </section>
          ) : null)}
        </StateView>
      ) : null}
      {pick ? null : <ErrorNotice error={write.error && isStale(write.error) ? null : write.error} />}
      <ConfirmDialog open={pick !== null} title={pick ? PT.chooseConfirmTitle(pick.name) : ''}
        confirmLabel={PT.chooseConfirm} busy={write.busy} onConfirm={choose} onCancel={() => setPick(null)}
        error={write.error ? patientMessage(write.error) : null}>
        <p>{PT.chooseConfirmBody}</p>
      </ConfirmDialog>
    </div>
  );
}
