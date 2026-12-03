import MemberDetail from '../../pages/operator/MemberDetail';
import Members from '../../pages/operator/Members';
import ReviewQueue from '../../pages/operator/ReviewQueue';
import { PlannedPage } from '../../ui/PlannedPage';

/** The operator pages (one lazy chunk), dispatched by the page table's path. Pages not built yet show their frame. */
export default function OperatorArea({ title, path }: { title: string; path: string }) {
  if (path === '/operator/review') return <ReviewQueue title={title} />;
  if (path === '/operator/members') return <Members title={title} />;
  if (path === '/operator/members/:id') return <MemberDetail title={title} />;
  return <PlannedPage title={title} />;
}
