import type { ResultFlag } from '../api/types';
import type { Badge } from './tone';

/** The LAB's own flag (the network keeps no thresholds, design §4.2a) — clinician words. */
export const FLAG_TEXT: Record<ResultFlag, Badge> = {
  NORMAL: { label: 'Normal', icon: 'check', tone: 'ok' },
  LOW: { label: 'Low', icon: 'down', tone: 'warning' },
  HIGH: { label: 'High', icon: 'up', tone: 'warning' },
  ABNORMAL: { label: 'Abnormal', icon: 'alert', tone: 'warning' },
  CRITICAL: { label: 'Critical', icon: 'critical', tone: 'critical' },
  CRITICAL_LOW: { label: 'Critical low', icon: 'critical', tone: 'critical' },
  CRITICAL_HIGH: { label: 'Critical high', icon: 'critical', tone: 'critical' },
};

/** The same flags in plain words for the patient's own pages. */
export const FLAG_PLAIN: Record<ResultFlag, string> = {
  NORMAL: "Within the lab's usual range",
  LOW: "Lower than the lab's usual range",
  HIGH: "Higher than the lab's usual range",
  ABNORMAL: 'Not what the lab usually expects',
  CRITICAL: 'The lab marked this as needing urgent attention',
  CRITICAL_LOW: "Much lower than the lab's usual range — the lab marked it as needing urgent attention",
  CRITICAL_HIGH: "Much higher than the lab's usual range — the lab marked it as needing urgent attention",
};
