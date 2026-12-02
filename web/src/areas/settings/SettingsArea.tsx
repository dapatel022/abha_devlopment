import { PlannedPage } from '../../ui/PlannedPage';

/** The settings pages (one lazy chunk). Each page is built by its own task of the plan; until then its frame shows. */
export default function SettingsArea({ title }: { title: string }) {
  return <PlannedPage title={title} />;
}
