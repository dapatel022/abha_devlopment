import type { Urgency } from '../api/types';
import { URGENCY_TEXT } from '../text/statuses';
import { Badge } from './Badge';

export function UrgencyBadge({ urgency }: { urgency: Urgency }) {
  return <Badge text={URGENCY_TEXT[urgency]} />;
}
