import { TEXT } from '../text/en';
import { OrderReference } from './OrderCode';
import { PersonName } from './PersonName';

/** Fixed at the top of every results view (positive identification, plan W-7): name, age/sex, order reference. */
export function PatientHeader({ name, ageSex, shortRef }: { name: string; ageSex: string; shortRef: string }) {
  return (
    <section className="patient-header" aria-label={TEXT.labels.patient}>
      <strong><PersonName name={name} /></strong>
      <span>{ageSex}</span>
      <OrderReference value={shortRef} />
    </section>
  );
}
