import type { ResultFlag } from '../api/types';
import { TEXT } from '../text/en';
import { FLAG_TEXT } from '../text/flags';
import { Badge } from './Badge';

/** The lab's flag in clinician words. A value the lab did not flag says so (never a blank that reads as "normal"). */
export function FlagBadge({ flag }: { flag: ResultFlag | null }) {
  if (flag === null) return <span className="muted">{TEXT.results.noFlag}</span>;
  return <Badge text={FLAG_TEXT[flag]} />;
}
