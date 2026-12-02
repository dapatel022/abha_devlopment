import type { OrderStatus, Urgency } from '../api/types';
import type { Badge } from './tone';

export const STATUS_TEXT: Record<OrderStatus, Badge> = {
  AWAITING_PATIENT_CHOICE: { label: 'Waiting for the patient to choose a lab', icon: 'clock', tone: 'info' },
  AWAITING_PATIENT_CONFIRMATION: { label: 'Waiting for the patient to confirm the lab', icon: 'clock', tone: 'info' },
  SENT: { label: 'Sent to the lab', icon: 'send', tone: 'info' },
  ACCEPTED: { label: 'Accepted by the lab', icon: 'check', tone: 'info' },
  DECLINED: { label: 'Declined by the lab', icon: 'cross', tone: 'warning' },
  SAMPLE_COLLECTED: { label: 'Sample collected', icon: 'flask', tone: 'info' },
  IN_TESTING: { label: 'In testing', icon: 'flask', tone: 'info' },
  REPORT_READY: { label: 'Some results ready', icon: 'alert', tone: 'info' },
  COMPLETED: { label: 'Completed', icon: 'check', tone: 'ok' },
  CANCELLED: { label: 'Cancelled', icon: 'cross', tone: 'neutral' },
  EXPIRED: { label: 'Expired', icon: 'clock', tone: 'neutral' },
  CLOSED_NOT_PERFORMED: { label: 'Closed — tests not performed', icon: 'cross', tone: 'warning' },
};

export const URGENCY_TEXT: Record<Urgency, Badge> = {
  ROUTINE: { label: 'Routine', icon: 'minus', tone: 'neutral' },
  URGENT: { label: 'Urgent', icon: 'urgent', tone: 'warning' },
};
