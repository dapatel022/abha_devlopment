/**
 * The lab list for an order (plan WEB A11; GET /api/v1/lab-list, backend/app/catalogue/router.py:lab_list). Rows are
 * rendered EXACTLY in the server's order (W-8, design §5): the only re-ordering is the server's `sort=distance|price`;
 * this file never sorts, filters, slices or de-duplicates rows (scripts/check-safety.mjs enforces it). The doctor's
 * shortlist is a mark, never a position. A name search only narrows the list, within the radius.
 */
import { useEffect, useState, type FormEvent } from 'react';
import { api, type ApiPath } from '../../api/client';
import { withQuery } from '../../api/path';
import type { Schemas } from '../../api/types';
import { formatPaise } from '../../format/money';
import { TEXT } from '../../text/en';
import { Badge } from '../../ui/Badge';
import { Field } from '../../ui/Field';
import { StateView } from '../../ui/StateView';
import { TestName } from '../../ui/TestName';
import { useApi } from '../../ui/useApi';

type LabListOut = Schemas['LabListOut'];
type LabListItem = Schemas['LabListItem'];
const T = TEXT.labPicker;
const LIMIT = 20;

interface Query { tests: string; pincode: string; name: string; sort: 'distance' | 'price'; offset: number }

function urlFor(q: Query, doctorId?: string): ApiPath {
  return withQuery('/api/v1/lab-list', { tests: q.tests, pincode: q.pincode, name: q.name || undefined, sort: q.sort,
    limit: LIMIT, offset: q.offset, doctor_id: doctorId });
}

function hours(lab: LabListItem): string {
  if (lab.opening_hours.length === 0) return T.noHours;
  return lab.opening_hours.map((h) => `${T.days[h.day] ?? h.day} ${h.opens}–${h.closes}`).join(', ');
}

function LabRow({ lab, checked, showMarks, onPick }: {
  lab: LabListItem; checked: boolean; showMarks: boolean; onPick(): void;
}) {
  return (
    <li className={checked ? 'lab-row chosen' : 'lab-row'}>
      <label className="lab-choice">
        <input type="radio" name="lab" checked={checked} onChange={onPick} />{' '}
        <span data-testid="lab-name" dir="auto" className="lab-name">{lab.name}</span>
      </label>
      {/* Distance and price set apart in words (web review r1, UX-5). */}
      <p className="lab-facts">
        <span className="lab-distance">{T.km(lab.distance_km)}</span>{T.factSeparator}
        <span className="lab-total">{T.total}: <strong>{formatPaise(lab.total_price_paise)}</strong></span>
      </p>
      {lab.accredited || (showMarks && lab.doctor_shortlisted) ? (
        <p className="actions">
          {lab.accredited ? <Badge text={{ label: T.accredited, icon: 'check', tone: 'ok' }} /> : null}
          {showMarks && lab.doctor_shortlisted ? <Badge text={{ label: T.shortlisted, icon: 'info', tone: 'info' }} /> : null}
        </p>
      ) : null}
      <ul className="lab-prices">
        {lab.prices.map((p) => <li key={p.code}><TestName code={p.code} /> {formatPaise(p.price_paise)}</li>)}
      </ul>
      <p className="muted">
        <span dir="auto">{[lab.address.line1, lab.address.city, lab.address.pincode].map((v) => v ?? '').join(', ')}</span>
        {' · '}{T.hours}: {hours(lab)}
      </p>
    </li>
  );
}

export function LabPicker({ tests, doctorId, showDoctorMarks, value, onChange }: {
  tests: string[]; doctorId?: string; showDoctorMarks: boolean; value: string | null;
  onChange(labId: string | null, name: string | null): void;
}) {
  const [pincode, setPincode] = useState('');
  const [name, setName] = useState('');
  const [sort, setSort] = useState<'distance' | 'price'>('distance');
  const [pinError, setPinError] = useState<string | null>(null);
  const [query, setQuery] = useState<Query | null>(null);
  const testKey = tests.join(',');

  // New tests: the old list (and choice) no longer answer the question.
  useEffect(() => { setQuery(null); }, [testKey]);

  const list = useApi<LabListOut | null>((signal) => (query
    ? api<LabListOut>('GET', urlFor(query, doctorId), { signal }) : Promise.resolve(null)),
  [query, doctorId], { isEmpty: (d) => d !== null && d.items.length === 0 });

  function onShow(e?: FormEvent) {
    e?.preventDefault();
    if (!/^[1-9]\d{5}$/.test(pincode.trim())) { setPinError(T.pincodeInvalid); return; }
    setPinError(null);
    onChange(null, null);
    setQuery({ tests: testKey, pincode: pincode.trim(), name: name.trim(), sort, offset: 0 });
  }

  function onSort(next: 'distance' | 'price') {
    setSort(next);
    if (query) setQuery({ ...query, sort: next, offset: 0 });
  }

  return (
    <div className="lab-picker">
      <div className="lab-search">
        <Field label={T.pincode} hint={T.pincodeHint} required error={pinError}>
          {(p) => <input {...p} inputMode="numeric" value={pincode} onChange={(e) => setPincode(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); onShow(); } }} />}
        </Field>
        <Field label={T.name} hint={T.nameHint}>
          {(p) => <input {...p} value={name} maxLength={100} onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); onShow(); } }} />}
        </Field>
        <fieldset className="inline">
          <legend>{T.order}</legend>
          <label><input type="radio" name="lab-sort" checked={sort === 'distance'} onChange={() => onSort('distance')} /> {T.nearest}</label>
          <label><input type="radio" name="lab-sort" checked={sort === 'price'} onChange={() => onSort('price')} /> {T.cheapest}</label>
        </fieldset>
        <button type="button" onClick={() => onShow()} disabled={tests.length === 0}>{T.show}</button>
        {tests.length === 0 ? <p className="hint">{T.chooseTestsFirst}</p> : null}
      </div>
      {query ? (
        <StateView result={list} empty={<p>{T.none}</p>}>
          {(data) => (data ? (
            <fieldset>
              <legend>{T.title}</legend>
              {data.location_approximate ? <p className="notice tone-info">{T.approximate}</p> : null}
              {query.name ? <p className="hint">{T.nameWithin(data.radius_km, query.pincode)}</p> : null}
              <ul className="lab-list">
                {data.items.map((lab) => (
                  <LabRow key={lab.lab_id} lab={lab} checked={value === lab.lab_id} showMarks={showDoctorMarks}
                    onPick={() => onChange(lab.lab_id, lab.name)} />
                ))}
              </ul>
              <nav className="pager" aria-label={T.title}>
                <p>{T.count(data.total, data.offset + 1, data.offset + data.items.length)}</p>
                <button type="button" disabled={data.offset === 0}
                  onClick={() => setQuery({ ...query, offset: Math.max(0, query.offset - LIMIT) })}>{T.previous}</button>
                <button type="button" disabled={data.offset + data.items.length >= data.total}
                  onClick={() => setQuery({ ...query, offset: query.offset + LIMIT })}>{T.next}</button>
              </nav>
            </fieldset>
          ) : null)}
        </StateView>
      ) : null}
    </div>
  );
}
