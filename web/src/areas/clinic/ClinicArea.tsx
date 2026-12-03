import NewOrder from '../../pages/clinic/NewOrder';
import OrdersList from '../../pages/clinic/OrdersList';
import { PlannedPage } from '../../ui/PlannedPage';

/** The clinic pages (one lazy chunk), dispatched by the page table's path. */
export default function ClinicArea({ title, path }: { title: string; path: string }) {
  if (path === '/orders') return <OrdersList title={title} />;
  if (path === '/orders/new') return <NewOrder title={title} />;
  return <PlannedPage title={title} />;
}
