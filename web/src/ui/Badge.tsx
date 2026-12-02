import type { Badge as BadgeText } from '../text/tone';
import { Icon } from './Icon';

/** Colour + icon + words, always together. */
export function Badge({ text }: { text: BadgeText }) {
  return <span className={`badge tone-${text.tone}`}><Icon name={text.icon} />{text.label}</span>;
}
