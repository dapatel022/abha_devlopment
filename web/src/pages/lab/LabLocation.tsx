/**
 * A lab's location from its pincode (plan WEB C3; backend B5 — `GET /api/v1/public/pincodes/{pincode}`, public, the SAME
 * centroid the lab list uses). Never typed coordinates, never a map pin (WD-8). An approximate pincode is refused by
 * the server (422 PINCODE_APPROXIMATE) and an unknown one too (422 PINCODE_UNKNOWN): their sentences are shown as sent.
 * Used by the lab's joining form (public chunk) and the lab's profile (lab chunk): its words are in text/location.ts.
 */
import { useEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { LOCATION } from '../../text/location';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { Icon } from '../../ui/Icon';
import { asApiError, useWrite } from '../../ui/useWrite';

export type PincodePoint = Schemas['PincodePoint'];
export const PINCODE_SHAPE = /^[1-9][0-9]{5}$/;

/** "Pincode for the lab's location" + "Find this pincode's location"; `onPoint` gets the server's point, or null when
 *  the pincode changes after a look-up (the old point no longer matches what is typed). */
export function LabLocation({ initialPincode, onPoint, error }: {
  initialPincode: string; onPoint(point: PincodePoint | null): void; error?: string | null;
}) {
  const [pincode, setPincode] = useState(initialPincode);
  const [point, setPoint] = useState<PincodePoint | null>(null);
  const [shape, setShape] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const write = useWrite();
  // A new pincode from the address above fills the box. Web review r2 (API2-20): ALSO after a look-up — the old point no
  // longer matches the address, so it is dropped and the person is asked to find the new one (never listed at the old
  // pincode's centre).
  const first = useRef(true);
  useEffect(() => {
    if (first.current) { first.current = false; return; }
    setPincode(initialPincode);
    if (point && point.pincode !== initialPincode) { setPoint(null); onPoint(null); setStale(true); }
  }, [initialPincode]);

  function change(next: string) {
    setPincode(next);
    if (point) { setPoint(null); onPoint(null); setStale(true); }
  }

  function find() {
    const typed = pincode.trim();
    if (!PINCODE_SHAPE.test(typed)) { setShape(LOCATION.pincodeShape); return; }
    setShape(null);
    setStale(false);
    void write.run(async () => {
      try {
        const found = await api<PincodePoint>('GET', apiPath`/api/v1/public/pincodes/${typed}`, { auth: 'none' });
        setPoint(found);
        onPoint(found);
      } catch (e) {
        setPoint(null);
        onPoint(null);
        // A refusal about the pincode (422 PINCODE_UNKNOWN / PINCODE_APPROXIMATE) is said ON the pincode field.
        const err = asApiError(e);
        if (err.field === 'pincode') { setShape(err.message); return; }
        throw e;
      }
    });
  }

  return (
    <fieldset>
      <legend>{LOCATION.title}</legend>
      <p className="hint">{LOCATION.explain}</p>
      <Field label={LOCATION.pincodeLabel} hint={LOCATION.pincodeHint} required error={shape ?? error ?? null}>
        {(p) => <input {...p} inputMode="numeric" autoComplete="off" value={pincode}
          onChange={(e) => change(e.target.value)} />}
      </Field>
      {stale ? <p className="hint">{LOCATION.stale}</p> : null}
      <button type="button" disabled={write.busy} onClick={find}>{write.busy ? LOCATION.finding : LOCATION.find}</button>
      <ErrorNotice error={write.error} />
      {point ? (
        <p role="status" className="notice tone-ok" data-testid="lab-location">
          <Icon name="check" /> {LOCATION.found(point.pincode, String(point.latitude), String(point.longitude))}
        </p>
      ) : null}
    </fieldset>
  );
}
