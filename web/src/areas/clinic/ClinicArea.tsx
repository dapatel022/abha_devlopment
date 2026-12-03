import ClinicSettings from '../../pages/clinic/ClinicSettings';
import NewOrder from '../../pages/clinic/NewOrder';
import OrderDetail from '../../pages/clinic/OrderDetail';
import OrdersList from '../../pages/clinic/OrdersList';
import Shortlist from '../../pages/clinic/Shortlist';
import { PlannedPage } from '../../ui/PlannedPage';

/** The clinic pages (one lazy chunk), dispatched by the page table's path. */
export default function ClinicArea({ title, path }: { title: string; path: string }) {
  if (path === '/orders') return <OrdersList title={title} />;
  if (path === '/orders/new') return <NewOrder title={title} />;
  if (path === '/orders/:id') return <OrderDetail title={title} />;
  if (path === '/clinic/settings') return <ClinicSettings title={title} />;
  if (path === '/clinic/shortlist') return <Shortlist title={title} />;
  return <PlannedPage title={title} />;
}
