/** The visual vocabulary every status-like badge uses: a tone (colour) AND an icon AND words — never colour alone. */
export type Tone = 'critical' | 'warning' | 'ok' | 'info' | 'neutral';
export type IconName = 'critical' | 'alert' | 'check' | 'clock' | 'cross' | 'info' | 'up' | 'down' | 'send' | 'urgent'
  | 'flask' | 'minus';
export interface Badge { label: string; icon: IconName; tone: Tone }
