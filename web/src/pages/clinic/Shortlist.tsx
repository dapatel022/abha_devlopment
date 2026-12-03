/**
 * A doctor's lab shortlist (plan WEB A14, W-9; GET/POST /api/v1/lab-shortlist, POST /lab-shortlist/{lab_id}/remove —
 * backend/app/catalogue/router.py; a DOCTOR, or a CLINIC_ADMIN who is a self-linked doctor — catalogue/shortlist.py). The shortlist is a MARK in the lab list, never a position (design
 * §5). A lab is found through the same server-ordered list as an order (LabPicker) for one chosen test.
 */
import { useState } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { TEXT } from '../../text/en';
import { ErrorNotice } from '../../ui/ErrorNotice';
import { Field } from '../../ui/Field';
import { IndiaTime } from '../../ui/IndiaTime';
import { PageFrame } from '../../ui/PageFrame';
import { StateView } from '../../ui/StateView';
import { useApi } from '../../ui/useApi';
import { useIntentKey } from '../../ui/intent';
import { useWrite } from '../../ui/useWrite';
import { LabPicker } from './LabPicker';

const T = TEXT.shortlist;

export default function Shortlist({ title }: { title: string }) {
  const list = useApi<Schemas['ShortlistPage']>((signal) => api('GET', '/api/v1/lab-shortlist', { signal }), []);
  const catalogue = useApi<Schemas['CataloguePage']>((signal) => api('GET', '/api/v1/catalogue/tests', { signal }), [],
    { isEmpty: () => false });
  const [test, setTest] = useState('');
  const [lab, setLab] = useState<{ id: string; name: string } | null>(null);
  const intent = useIntentKey();
  const write = useWrite();

  function add() {
    if (!lab) return;
    const body = { lab_id: lab.id };
    void write.run(async () => {
      await intent.run(body, (idempotencyKey) => api('POST', '/api/v1/lab-shortlist', { body, idempotencyKey }));
      setLab(null);
      list.reload();
    });
  }

  function remove(labId: string) {
    void write.run(async () => {
      await api('POST', apiPath`/api/v1/lab-shortlist/${labId}/remove`);
      list.reload();
    });
  }

  return (
    <PageFrame title={title}>
      <p className="notice tone-info">{T.explain}</p>
      <h2>{T.yours}</h2>
      {/* A clinic admin reaches this page too (a solo doctor who joined as admin keeps a shortlist — API-11); an admin
          who is not a doctor of the clinic is told so in words. */}
      <StateView result={list} empty={<p>{T.empty}</p>} errorText={{ forbidden: T.notADoctor }}>
        {(data) => (
          <ul>
            {data.items.map((e) => (
              <li key={e.id}>
                <span dir="auto">{e.name}</span>{e.can_receive_orders ? null : <> — <em>{T.notTaking}</em></>}
                {' '}<span className="muted">({T.added} <IndiaTime iso={e.added_at} />)</span>{' '}
                <button type="button" disabled={write.busy} onClick={() => remove(e.lab_id)}>{T.remove(e.name)}</button>
              </li>
            ))}
          </ul>
        )}
      </StateView>
      <ErrorNotice error={write.error} />
      <h2>{T.addTitle}</h2>
      <StateView result={catalogue}>
        {(data) => (
          <Field label={T.findFor}>
            {(p) => (
              <select {...p} value={test} onChange={(e) => { setTest(e.target.value); setLab(null); }}>
                <option value="">{TEXT.join.choose}</option>
                {data.items.map((t) => <option key={t.code} value={t.code}>{t.name}</option>)}
              </select>
            )}
          </Field>
        )}
      </StateView>
      {test ? (
        <LabPicker tests={[test]} showDoctorMarks value={lab?.id ?? null}
          onChange={(id, name) => setLab(id && name ? { id, name } : null)} />
      ) : null}
      {lab ? (
        <button type="button" className="primary" disabled={write.busy} onClick={add}>{T.add(lab.name)}</button>
      ) : null}
    </PageFrame>
  );
}
