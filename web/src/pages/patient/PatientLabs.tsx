/**
 * The patient's lab list (plan WEB A20; GET /api/v1/patient/order/labs — backend/app/orders/router_patient.py). Rows
 * are rendered EXACTLY in the server's order (W-8, design §5): the only re-ordering is the server's
 * `sort=distance|price`; this file never sorts, filters, slices or de-duplicates rows (scripts/check-safety.mjs). There
 * are no doctor marks on the patient's list. A name search only narrows the list, within the radius.
 */
import { useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import type { Schemas } from '../../api/types';
import { formatPaise } from '../../format/money';
import { PT } from '../../text/patient';
import { Badge } from '../../ui/Badge';
import { ConfirmDialog } from '../../ui/ConfirmDialog';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useWrite } from '../../ui/useWrite';

type LabList = Schemas['PatientLabList'];
type LabItem = Schemas['PatientListItem'];
const LIMIT = 20;

type Where = { pincode: string } | { lat: number; lon: number };
interface Query { where: Where; name: string; sort: 'distance' | 'price'; offset: number }

function urlFor(q: Query): `/api/v1/${string}` {
  const params = new URLSearchParams();
  if ('pincode' in q.where) params.set('pincode', q.where.pincode);
  else { params.set('lat', q.where.lat.toFixed(5)); params.set('lon', q.where.lon.toFixed(5)); }
  if (q.name) params.set('name', q.name);
  params.set('sort', q.sort);
  params.set('limit', String(LIMIT));
  params.set('offset', String(q.offset));
  return `/api/v1/patient/order/labs?${params.toString()}`;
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
      <h3 className="lab-name" data-testid="lab-name" dir="auto">{lab.name}</h3>
      <span className="lab-distance">{PT.km(lab.distance_km)}</span>
      <span className="lab-total">{PT.total}: <strong>{formatPaise(lab.total_price_paise)}</strong></span>
      {lab.accredited ? <Badge text={{ label: PT.accredited, icon: 'check', tone: 'ok' }} /> : null}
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

export function PatientLabs({ tests, onChosen }: {
  tests: ReadonlyArray<{ code: string; name: string }>; onChosen(order: Schemas['PatientOrderOut']): void;
}) {
  const [pincode, setPincode] = useState('');
  const [name, setName] = useState('');
  const [sort, setSort] = useState<'distance' | 'price'>('distance');
  const [pinError, setPinError] = useState<string | null>(null);
  const [locNote, setLocNote] = useState<string | null>(null);
  const [query, setQuery] = useState<Query | null>(null);
  const [pick, setPick] = useState<LabItem | null>(null);
  const write = useWrite();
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
      const out = await api<Schemas['PatientOrderOut']>('POST', '/api/v1/patient/order/choose',
        { auth: 'patient', body: { lab_id: lab.lab_id } });
      setPick(null);
      onChosen(out);
    });
  }

  return (
    <div className="lab-picker">
      <form className="lab-search" onSubmit={onShow} noValidate>
        <Field label={PT.pincode} hint={PT.pincodeHint} required error={pinError}>
          {(p) => <input {...p} inputMode="numeric" autoComplete="postal-code" value={pincode}
            onChange={(e) => setPincode(e.target.value)} />}
        </Field>
        <button type="button" onClick={fromMyLocation}>{PT.useLocation}</button>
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
        <StateView result={list} empty={<p>{PT.none}</p>}>
          {(data) => (data ? (
            <section aria-label={PT.chooseTitle}>
              {data.location_approximate ? <p className="notice tone-info">{PT.approximate}</p> : null}
              {data.name_search_within_radius ? <p className="hint">{PT.nameWithin(data.radius_km)}</p> : null}
              <ul className="lab-list">
                {data.items.map((lab) => (
                  <LabRow key={lab.lab_id} lab={lab} names={names} busy={write.busy} onChoose={() => setPick(lab)} />
                ))}
              </ul>
              <nav className="pager" aria-label={PT.chooseTitle}>
                <p>{PT.count(data.total, data.offset + 1, data.offset + data.items.length)}</p>
                <button type="button" disabled={data.offset === 0}
                  onClick={() => setQuery({ ...query, offset: Math.max(0, query.offset - LIMIT) })}>{PT.previous}</button>
                <button type="button" disabled={data.offset + data.items.length >= data.total}
                  onClick={() => setQuery({ ...query, offset: query.offset + LIMIT })}>{PT.next}</button>
              </nav>
            </section>
          ) : null)}
        </StateView>
      ) : null}
      <ErrorNotice error={write.error} />
      <ConfirmDialog open={pick !== null} title={pick ? PT.chooseConfirmTitle(pick.name) : ''}
        confirmLabel={PT.chooseConfirm} busy={write.busy} onConfirm={choose} onCancel={() => setPick(null)}>
        <p>{PT.chooseConfirmBody}</p>
      </ConfirmDialog>
    </div>
  );
}
