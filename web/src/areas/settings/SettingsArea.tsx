import ApiKeys from '../../pages/settings/ApiKeys';
import People from '../../pages/settings/People';
import Webhooks from '../../pages/settings/Webhooks';
import { PlannedPage } from '../../ui/PlannedPage';

/** The settings pages shared by clinic and lab admins (one lazy chunk; plan WEB A9). */
export default function SettingsArea({ title, path }: { title: string; path: string }) {
  if (path === '/settings/api-keys') return <ApiKeys title={title} />;
  if (path === '/settings/webhooks') return <Webhooks title={title} />;
  if (path === '/settings/people') return <People title={title} />;
  return <PlannedPage title={title} />;
}
