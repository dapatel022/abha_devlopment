/**
 * Every secret and personal value a run creates (phones, names, codes, tokens, keys) is written to the file named by
 * E2E_SECRETS_FILE (mode 0600, made and deleted by scripts/verify/web-e2e.sh) so the script can scan the API, worker
 * and preview logs for each of them. Nothing here is ever printed.
 */
import { appendFileSync } from 'node:fs';

const seen = new Set<string>();

export function remember(value: string): void {
  const v = value.trim();
  if (v.length < 4 || seen.has(v)) return;
  seen.add(v);
  const file = process.env.E2E_SECRETS_FILE;
  if (file) appendFileSync(file, `${v}\n`, { mode: 0o600 });
}

export function remembered(): string[] {
  return [...seen];
}
