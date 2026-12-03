import type { ApiError } from '../api/errors';
import { Icon } from './Icon';
import { messageOf } from './useWrite';

/** A failed write, said once (role="alert"): our words for network/server trouble, the API's own words otherwise. */
export function ErrorNotice({ error }: { error: ApiError | null }) {
  if (!error) return null;
  return (
    <div role="alert" className="notice tone-warning">
      <Icon name="alert" />
      <p>{messageOf(error)}</p>
    </div>
  );
}
