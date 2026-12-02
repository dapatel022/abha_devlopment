import type { ReactNode } from 'react';
import { kindOf, type ErrorKind } from '../api/errors';
import { TEXT } from '../text/en';
import { Icon } from './Icon';
import type { ApiState } from './useApi';

/**
 * Loading / error / empty / ready for one read. "Try again" only where trying again can help (network, server);
 * a refusal shows the API's own words (rendered as sent) unless the page words that kind itself.
 */
export function StateView<T>({ result, children, empty, errorText }: {
  result: ApiState<T>;
  children: (data: T) => ReactNode;
  empty?: ReactNode;
  errorText?: Partial<Record<ErrorKind, string>>;
}) {
  if (result.state === 'loading') {
    return <p role="status" className="muted">{TEXT.state.loading}</p>;
  }
  if (result.state === 'error' && result.error) {
    const kind = kindOf(result.error);
    const message = errorText?.[kind]
      ?? (kind === 'network' || kind === 'server' ? TEXT.state[kind] : result.error.message);
    return (
      <div role="alert" className="notice tone-warning">
        <Icon name="alert" />
        <p>{message}</p>
        {kind === 'network' || kind === 'server'
          ? <button type="button" onClick={result.reload}>{TEXT.state.retry}</button> : null}
      </div>
    );
  }
  if (result.state === 'empty') {
    return <div className="empty">{empty ?? <p>{TEXT.state.empty}</p>}</div>;
  }
  return <>{result.data !== undefined ? children(result.data) : null}</>;
}
