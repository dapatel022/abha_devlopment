import AbhaReadiness from '../../pages/lab/AbhaReadiness';
import Counter from '../../pages/lab/Counter';
import LabBilling from '../../pages/lab/LabBilling';
import LabOrder from '../../pages/lab/LabOrder';
import LabOrders from '../../pages/lab/LabOrders';
import LabProfile from '../../pages/lab/LabProfile';
import LabTests from '../../pages/lab/LabTests';
import OwnReport from '../../pages/lab/OwnReport';
import { PlannedPage } from '../../ui/PlannedPage';

/** The lab pages (one lazy chunk), dispatched by the page table's path. Pages not built yet show their frame. */
export default function LabArea({ title, path }: { title: string; path: string }) {
  if (path === '/lab/orders') return <LabOrders title={title} />;
  if (path === '/lab/orders/:id') return <LabOrder title={title} />;
  if (path === '/lab/counter') return <Counter title={title} />;
  if (path === '/lab/reports/:id') return <OwnReport title={title} />;
  if (path === '/lab/tests') return <LabTests title={title} />;
  if (path === '/lab/profile') return <LabProfile title={title} />;
  if (path === '/lab/abha') return <AbhaReadiness title={title} />;
  if (path === '/lab/billing') return <LabBilling title={title} />;
  return <PlannedPage title={title} />;
}
