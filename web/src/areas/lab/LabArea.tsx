import { PlannedPage } from '../../ui/PlannedPage';

/** The lab pages (one lazy chunk). Each page is built by its own task of the plan; until then its frame shows. */
export default function LabArea({ title }: { title: string; path: string }) {
  return <PlannedPage title={title} />;
}
