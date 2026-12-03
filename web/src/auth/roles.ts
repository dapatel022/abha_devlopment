/**
 * Who may open which page, and which pages each role sees in its menu — ONE table, so the menu and the guard never
 * disagree. Roles: backend/app/people/models.py:UserRole. The API decides what each role may DO; this table only keeps
 * people out of pages that would refuse them (design §3, §7.4; plan W-9: a DOCTOR orders and keeps a shortlist).
 */
export type Role = 'DOCTOR' | 'CLINIC_STAFF' | 'CLINIC_ADMIN' | 'LAB_STAFF' | 'LAB_ADMIN' | 'OPERATOR';
export type Area = 'clinic' | 'lab' | 'operator' | 'settings';

const ROLES: readonly Role[] = ['DOCTOR', 'CLINIC_STAFF', 'CLINIC_ADMIN', 'LAB_STAFF', 'LAB_ADMIN', 'OPERATOR'];

export function asRole(value: string | null | undefined): Role | null {
  return ROLES.find((r) => r === value) ?? null;
}

export interface PageDef {
  path: string;
  title: string;
  area: Area;
  roles: readonly Role[];
  /** The menu label, when the page is in the menu. */
  nav?: string;
}

const CLINIC: readonly Role[] = ['DOCTOR', 'CLINIC_STAFF', 'CLINIC_ADMIN'];
const LAB: readonly Role[] = ['LAB_STAFF', 'LAB_ADMIN'];
const ADMINS: readonly Role[] = ['CLINIC_ADMIN', 'LAB_ADMIN'];
const OPERATOR: readonly Role[] = ['OPERATOR'];

/** Menu order is this table's order. */
export const PAGES: readonly PageDef[] = [
  { path: '/orders', title: 'Orders', area: 'clinic', roles: CLINIC, nav: 'Orders' },
  { path: '/orders/new', title: 'New order', area: 'clinic', roles: CLINIC, nav: 'New order' },
  { path: '/orders/:id', title: 'Order', area: 'clinic', roles: CLINIC },
  // A clinic admin who is a self-linked doctor keeps a shortlist too (catalogue/shortlist.py; web review r1, API-11).
  { path: '/clinic/shortlist', title: 'Shortlist', area: 'clinic', roles: ['DOCTOR', 'CLINIC_ADMIN'], nav: 'Shortlist' },
  { path: '/clinic/settings', title: 'Clinic settings', area: 'clinic', roles: ['CLINIC_ADMIN'], nav: 'Settings' },
  { path: '/lab/orders', title: 'Lab orders', area: 'lab', roles: LAB, nav: 'Lab orders' },
  { path: '/lab/orders/:id', title: 'Lab order', area: 'lab', roles: LAB },
  { path: '/lab/counter', title: 'Counter', area: 'lab', roles: LAB, nav: 'Counter' },
  // A report the lab sent, by its id — also after the order moved (ruling F-4; plan WEB A17).
  { path: '/lab/reports/:id', title: 'Your report', area: 'lab', roles: LAB },
  { path: '/lab/tests', title: 'Tests and prices', area: 'lab', roles: ['LAB_ADMIN'], nav: 'Tests and prices' },
  { path: '/lab/profile', title: 'Profile', area: 'lab', roles: ['LAB_ADMIN'], nav: 'Profile' },
  { path: '/lab/abha', title: 'ABHA', area: 'lab', roles: ['LAB_ADMIN'], nav: 'ABHA' },
  { path: '/lab/billing', title: 'Billing', area: 'lab', roles: ['LAB_ADMIN'], nav: 'Billing' },
  { path: '/settings/api-keys', title: 'API keys', area: 'settings', roles: ADMINS, nav: 'API keys' },
  { path: '/settings/webhooks', title: 'Webhooks', area: 'settings', roles: ADMINS, nav: 'Webhooks' },
  { path: '/settings/people', title: 'People', area: 'settings', roles: ADMINS, nav: 'People' },
  { path: '/operator/review', title: 'Review queue', area: 'operator', roles: OPERATOR, nav: 'Review queue' },
  { path: '/operator/members', title: 'Members', area: 'operator', roles: OPERATOR, nav: 'Members' },
  { path: '/operator/members/:id', title: 'Member', area: 'operator', roles: OPERATOR },
  { path: '/operator/catalogue', title: 'Catalogue', area: 'operator', roles: OPERATOR, nav: 'Catalogue' },
  { path: '/operator/critical-alerts', title: 'Critical alerts', area: 'operator', roles: OPERATOR, nav: 'Critical alerts' },
  { path: '/operator/orders/:id', title: 'Order support', area: 'operator', roles: OPERATOR },
  { path: '/operator/texts', title: 'Texts', area: 'operator', roles: OPERATOR, nav: 'Texts' },
  { path: '/operator/abdm', title: 'ABDM', area: 'operator', roles: OPERATOR, nav: 'ABDM' },
  { path: '/operator/billing', title: 'Billing documents', area: 'operator', roles: OPERATOR, nav: 'Billing' },
  { path: '/operator/billing/labs/:id', title: 'Lab billing', area: 'operator', roles: OPERATOR },
  { path: '/operator/dhis', title: 'DHIS', area: 'operator', roles: OPERATOR, nav: 'DHIS' },
];

export function navFor(role: Role): Array<{ to: string; label: string }> {
  return PAGES.filter((p) => p.nav && p.roles.includes(role)).map((p) => ({ to: p.path, label: p.nav as string }));
}

export function homeFor(role: Role): string {
  if (role === 'OPERATOR') return '/operator/review';
  if (role === 'LAB_STAFF' || role === 'LAB_ADMIN') return '/lab/orders';
  return '/orders';
}
