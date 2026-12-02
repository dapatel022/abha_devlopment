import { formatPaise } from '../format/money';

export function Money({ paise }: { paise: number }) {
  return <span className="mono money">{formatPaise(paise)}</span>;
}
