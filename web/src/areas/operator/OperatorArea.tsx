import Abdm from '../../pages/operator/Abdm';
import BillingDocuments from '../../pages/operator/BillingDocuments';
import BillingLab from '../../pages/operator/BillingLab';
import Catalogue from '../../pages/operator/Catalogue';
import CriticalAlerts from '../../pages/operator/CriticalAlerts';
import Dhis from '../../pages/operator/Dhis';
import { MemberActions } from '../../pages/operator/MemberActions';
import MemberDetail from '../../pages/operator/MemberDetail';
import OrderSupport from '../../pages/operator/OrderSupport';
import Members from '../../pages/operator/Members';
import ReviewQueue from '../../pages/operator/ReviewQueue';
import Texts from '../../pages/operator/Texts';
import { PlannedPage } from '../../ui/PlannedPage';

/** The operator pages (one lazy chunk), dispatched by the page table's path. Pages not built yet show their frame. */
export default function OperatorArea({ title, path }: { title: string; path: string }) {
  if (path === '/operator/review') return <ReviewQueue title={title} />;
  if (path === '/operator/members') return <Members title={title} />;
  if (path === '/operator/members/:id') {
    return <MemberDetail title={title} actions={(view, id, reload) => <MemberActions view={view} memberId={id} reload={reload} />} />;
  }
  if (path === '/operator/catalogue') return <Catalogue title={title} />;
  if (path === '/operator/critical-alerts') return <CriticalAlerts title={title} />;
  if (path === '/operator/orders/:id') return <OrderSupport title={title} />;
  if (path === '/operator/texts') return <Texts title={title} />;
  if (path === '/operator/abdm') return <Abdm title={title} />;
  if (path === '/operator/billing') return <BillingDocuments title={title} />;
  if (path === '/operator/billing/labs/:id') return <BillingLab title={title} />;
  if (path === '/operator/dhis') return <Dhis title={title} />;
  return <PlannedPage title={title} />;
}
