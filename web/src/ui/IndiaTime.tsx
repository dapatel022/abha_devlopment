import { formatIST } from '../format/time';

export function IndiaTime({ iso }: { iso: string }) {
  return <time dateTime={iso}>{formatIST(iso)}</time>;
}
