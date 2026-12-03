import { PlannedPage } from '../../ui/PlannedPage';

/** The clinic pages (one lazy chunk). Each page is built by its own task of the plan; until then its frame shows. */
export default function ClinicArea({ title }: { title: string; path: string }) {
  return <PlannedPage title={title} />;
}
