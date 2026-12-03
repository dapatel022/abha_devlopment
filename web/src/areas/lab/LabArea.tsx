import AbhaReadiness from '../../pages/lab/AbhaReadiness';
import LabProfile from '../../pages/lab/LabProfile';
import LabTests from '../../pages/lab/LabTests';
import { PlannedPage } from '../../ui/PlannedPage';

/** The lab pages (one lazy chunk), dispatched by the page table's path. Pages not built yet show their frame. */
export default function LabArea({ title, path }: { title: string; path: string }) {
  if (path === '/lab/tests') return <LabTests title={title} />;
  if (path === '/lab/profile') return <LabProfile title={title} />;
  if (path === '/lab/abha') return <AbhaReadiness title={title} />;
  return <PlannedPage title={title} />;
}
