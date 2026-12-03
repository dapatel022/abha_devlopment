/** Indian states and union territories as the API codes them (backend/app/india.py:IndianState). A new backend code
 *  fails `tsc` here (DONT-DO #56). */
import type { Schemas } from '../api/types';

export type IndianState = Schemas['IndianState'];

export const STATE_NAMES: Record<IndianState, string> = {
  AN: 'Andaman and Nicobar Islands', AP: 'Andhra Pradesh', AR: 'Arunachal Pradesh', AS: 'Assam', BR: 'Bihar',
  CH: 'Chandigarh', CG: 'Chhattisgarh', DH: 'Dadra and Nagar Haveli and Daman and Diu', DL: 'Delhi', GA: 'Goa',
  GJ: 'Gujarat', HP: 'Himachal Pradesh', HR: 'Haryana', JH: 'Jharkhand', JK: 'Jammu and Kashmir', KA: 'Karnataka',
  KL: 'Kerala', LA: 'Ladakh', LD: 'Lakshadweep', MH: 'Maharashtra', ML: 'Meghalaya', MN: 'Manipur',
  MP: 'Madhya Pradesh', MZ: 'Mizoram', NL: 'Nagaland', OD: 'Odisha', PB: 'Punjab', PY: 'Puducherry', RJ: 'Rajasthan',
  SK: 'Sikkim', TN: 'Tamil Nadu', TR: 'Tripura', TS: 'Telangana', UK: 'Uttarakhand', UP: 'Uttar Pradesh',
  WB: 'West Bengal',
};

/** [code, name] in name order, for a select. */
export const STATES: ReadonlyArray<[IndianState, string]> = (Object.entries(STATE_NAMES) as Array<[IndianState, string]>)
  .sort((a, b) => a[1].localeCompare(b[1]));

/** Medical councils the API accepts: NMC or SMC-<state> (backend/app/india.py:COUNCILS). */
export const COUNCILS: ReadonlyArray<[string, string]> = [
  ['NMC', 'National Medical Commission (NMC)'],
  ...STATES.map(([code, name]): [string, string] => [`SMC-${code}`, `${name} Medical Council (SMC-${code})`]),
];
