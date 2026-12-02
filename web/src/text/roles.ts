import type { Role } from '../auth/roles';

export const ROLE_TEXT: Record<Role, string> = {
  DOCTOR: 'Doctor',
  CLINIC_STAFF: 'Clinic staff',
  CLINIC_ADMIN: 'Clinic admin',
  LAB_STAFF: 'Lab staff',
  LAB_ADMIN: 'Lab admin',
  OPERATOR: 'Network operator',
};
