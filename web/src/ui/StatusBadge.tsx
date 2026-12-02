import type { OrderStatus } from '../api/types';
import { STATUS_TEXT } from '../text/statuses';
import { Badge } from './Badge';

export function StatusBadge({ status }: { status: OrderStatus }) {
  return <Badge text={STATUS_TEXT[status]} />;
}
