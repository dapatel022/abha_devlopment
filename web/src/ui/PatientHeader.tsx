import { TEXT } from '../text/en';
import { OrderReference } from './OrderCode';
import { PersonName } from './PersonName';

/** Fixed at the top of every results view (positive identification, plan W-7): name, age/sex, order reference.
 *  `label` names the region and `lead` opens it (the patient's page: "Results for", plan WEB B9 / UX-7). */
export function PatientHeader({ name, ageSex, shortRef, label = TEXT.labels.patient, lead }: {
  name: string; ageSex: string; shortRef: string; label?: string; lead?: string;
}) {
  return (
    <section className="patient-header" aria-label={label}>
      {lead ? <span className="muted">{lead}</span> : null}
      <strong><PersonName name={name} /></strong>
      <span>{ageSex}</span>
      <OrderReference value={shortRef} />
    </section>
  );
}
