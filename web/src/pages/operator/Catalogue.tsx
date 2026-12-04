/**
 * The test catalogue (plan WEB A22b; GET /api/v1/catalogue/tests?include_retired=true, POST /admin/catalogue/tests
 * with an Idempotency-Key, POST /admin/catalogue/tests/{code}/retire — backend/app/catalogue/router*.py). Retiring asks
 * first: the test can no longer be ordered; orders that have it keep it.
 */
import { useState, type FormEvent } from 'react';
import { api } from '../../api/client';
import { apiPath } from '../../api/path';
import type { Schemas } from '../../api/types';
import { FAMILY_RULE_TEXT, OT, SPECIMEN_TEXT, type Op } from '../../text/operator';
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

const C = OT.catalogue;
const SPECIMENS = Object.keys(SPECIMEN_TEXT) as Op['Specimen'][];

export default function Catalogue({ title }: { title: string }) {
  const list = useApi<Schemas['CataloguePage']>((signal) => api('GET', '/api/v1/catalogue/tests?include_retired=true',
    { signal }), []);
  const [code, setCode] = useState('');
  const [name, setName] = useState('');
  const [specimen, setSpecimen] = useState<Op['Specimen']>('WHOLE_BLOOD');
  const [loinc, setLoinc] = useState('');
  const [components, setComponents] = useState('');
  const [added, setAdded] = useState<string | null>(null);
  const [retiring, setRetiring] = useState<string | null>(null);
  const [componentsError, setComponentsError] = useState<string | null>(null);
  const intent = useIntentKey();
  const write = useWrite();
  const retire = useWrite();

  function add(e: FormEvent) {
    e.preventDefault();
    const parts = components.split(',').map((c) => c.trim().toUpperCase()).filter(Boolean);
    const body = { code: code.trim().toUpperCase(), name: name.trim(), specimen,
      ...(loinc.trim() ? { loinc_code: loinc.trim() } : {}), ...(parts.length ? { components: parts } : {}) };
    if (!body.code || !body.name) return;
    // A panel has at least two components (catalogue/schemas.py) — said here, not as "Request is not valid" (API-21).
    if (parts.length === 1) { setComponentsError(C.panelTooSmall); return; }
    setComponentsError(null);
    setAdded(null);
    void write.run(async () => {
      const out = await intent.run(body, (idempotencyKey) => api<Op['CatalogueTestOut']>('POST',
        '/api/v1/admin/catalogue/tests', { body, idempotencyKey }));
      setAdded(C.added(out.code));
      setCode(''); setName(''); setLoinc(''); setComponents('');
      list.reload();
    });
  }

  function doRetire() {
    const target = retiring;
    if (!target) return;
    void retire.run(async () => {
      await api('POST', apiPath`/api/v1/admin/catalogue/tests/${target}/retire`);
      setRetiring(null);
      list.reload();
    });
  }

  return (
    <PageFrame title={title}>
      <section aria-labelledby="add-test">
        <h2 id="add-test">{C.addTitle}</h2>
        <form onSubmit={add} noValidate onKeyDown={noImplicitSubmit}>
          <Field label={C.code} hint={C.codeHint} required>
            {(p) => <input {...p} value={code} className="mono" maxLength={32} onChange={(e) => setCode(e.target.value)} />}
          </Field>
          <Field label={C.name} required>
            {(p) => <input {...p} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />}
          </Field>
          <Field label={C.specimen}>
            {(p) => <select {...p} value={specimen} onChange={(e) => setSpecimen(e.target.value as Op['Specimen'])}>
              {SPECIMENS.map((s) => <option key={s} value={s}>{SPECIMEN_TEXT[s]}</option>)}
            </select>}
          </Field>
          <Field label={C.loinc}>
            {(p) => <input {...p} value={loinc} className="mono" maxLength={20} onChange={(e) => setLoinc(e.target.value)} />}
          </Field>
          <Field label={C.components} error={componentsError}>
            {(p) => <input {...p} value={components} className="mono" onChange={(e) => setComponents(e.target.value)} />}
          </Field>
          <button type="submit" className="primary" disabled={write.busy || !code.trim() || !name.trim()}>{C.add}</button>
        </form>
        {added ? <p role="status" className="notice tone-ok"><Icon name="check" /> {added}</p> : null}
        <ErrorNotice error={write.error} />
      </section>
      <section aria-labelledby="tests">
        <h2 id="tests">{C.list}</h2>
        {retiring ? null : <ErrorNotice error={retire.error} />}
        <StateView result={list}>
          {(data) => (
            <div className="table-wrap"><table>
              <thead><tr><th scope="col">{C.code}</th><th scope="col">{C.name}</th><th scope="col">{C.specimen}</th>
                <th scope="col">LOINC</th><th scope="col">{C.retired}</th><th scope="col"><span className="sr-only">{C.retire('')}</span></th></tr></thead>
              <tbody>
                {data.items.map((t) => (
                  <tr key={t.code}>
                    <td className="mono">{t.code}</td>
                    <td>{t.name}{t.is_panel ? ` (${C.panel}: ${t.components.join(', ')})` : ''}
                      <div className="hint">{FAMILY_RULE_TEXT[t.family_rule]}</div></td>
                    <td>{SPECIMEN_TEXT[t.specimen]}</td>
                    <td className="mono">{t.loinc_code ?? ''}</td>
                    <td>{t.retired ? C.retired : ''}</td>
                    <td>{t.retired ? null : <button type="button" disabled={retire.busy} onClick={() => { retire.setError(null); setRetiring(t.code); }}>{C.retire(t.code)}</button>}</td>
                  </tr>
                ))}
              </tbody>
            </table></div>
          )}
        </StateView>
      </section>
      <ConfirmDialog open={retiring !== null} title={retiring ? C.retireConfirm(retiring) : ''} confirmLabel={OT.actions.confirm}
        danger busy={retire.busy} onConfirm={doRetire} onCancel={() => setRetiring(null)} error={retire.error}>
        <p>{C.retireBody}</p>
      </ConfirmDialog>
    </PageFrame>
  );
}
