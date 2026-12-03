import { Link, useLocation } from 'react-router';
import ClinicSettings from '../../pages/clinic/ClinicSettings';
import NewOrder from '../../pages/clinic/NewOrder';
import OrdersList from '../../pages/clinic/OrdersList';
import Shortlist from '../../pages/clinic/Shortlist';
import { TEXT } from '../../text/en';
import { Icon } from '../../ui/Icon';
import { PlannedPage } from '../../ui/PlannedPage';

/**
 * The order's own page is task A12. Until then a just-placed order is confirmed here, where "Place order" lands
 * (web review r1, UX-33) — the reference only, never patient details.
 */
function OrderPage({ title }: { title: string }) {
  const placed = (useLocation().state as { placed?: string } | null)?.placed;
  return (
    <>
      {placed ? (
        <div role="status" className="notice tone-ok">
          <Icon name="check" /><p>{TEXT.newOrder.placed(placed)} <Link to="/orders">{TEXT.newOrder.backToOrders}</Link></p>
        </div>
      ) : null}
      <PlannedPage title={title} />
    </>
  );
}

/** The clinic pages (one lazy chunk), dispatched by the page table's path. */
export default function ClinicArea({ title, path }: { title: string; path: string }) {
  if (path === '/orders') return <OrdersList title={title} />;
  if (path === '/orders/new') return <NewOrder title={title} />;
  if (path === '/orders/:id') return <OrderPage title={title} />;
  if (path === '/clinic/settings') return <ClinicSettings title={title} />;
  if (path === '/clinic/shortlist') return <Shortlist title={title} />;
  return <PlannedPage title={title} />;
}
