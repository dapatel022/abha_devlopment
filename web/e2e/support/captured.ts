/**
 * The local message capture (ENVIRONMENT=local): texts the worker "delivered" are read back through the backend's own
 * CLI (`app.cli messages-list` / `messages-show`), exactly as the live checks in scripts/verify do. Codes and links
 * read here are recorded as run secrets so the log scan of scripts/verify/web-e2e.sh looks for them.
 */
import { execFile } from 'node:child_process';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { remember } from './secrets';

const run = promisify(execFile);
export const BACKEND = resolve(dirname(fileURLToPath(import.meta.url)), '../../../backend');
const PYTHON = resolve(BACKEND, '.venv/bin/python');
const sleep = (ms: number) => new Promise((r) => { setTimeout(r, ms); });

/** Environment for backend CLI processes: none of the harness's own secrets (operator key, database passwords). */
function cliEnv(): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const name of ['PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR']) if (process.env[name]) env[name] = process.env[name];
  return env;
}

/** `python -m app.cli …` in backend/ (it reads backend/.env itself). Arguments never carry a secret. */
export async function cli(args: string[]): Promise<string> {
  try {
    const { stdout } = await run(PYTHON, ['-m', 'app.cli', ...args], { cwd: BACKEND, env: cliEnv(), timeout: 60_000,
      maxBuffer: 4 * 1024 * 1024 });
    return stdout;
  } catch (e) {
    const err = e as { code?: unknown; signal?: unknown; stderr?: unknown };
    const last = String(err.stderr ?? '').trim().split('\n').pop() ?? '';
    throw new Error(`app.cli ${args[0]} failed (code ${String(err.code)}, signal ${String(err.signal)}): `
      + last.replace(/\+?\d{10,}/g, '…').slice(0, 200));
  }
}

/** A read-only CLI call, tried again on failure (a loaded host can stall one Python start). */
async function cliRead(args: string[]): Promise<string> {
  for (let attempt = 1; ; attempt += 1) {
    try { return await cli(args); } catch (e) { if (attempt >= 3) throw e; await sleep(2000); }
  }
}

export interface CapturedRow { id: string; createdAt: string; template: string; channel: string; status: string }

export async function messagesTo(phone: string, limit = 10): Promise<CapturedRow[]> {
  const out = await cliRead(['messages-list', '--to', phone, '--limit', String(limit)]);
  return out.split('\n').filter((l) => l.trim() !== '').map((line) => {
    const [id = '', createdAt = '', template = '', channel = '', , status = ''] = line.split('\t');
    return { id, createdAt, template, channel, status };
  });
}

/** The ids of the messages to a phone now — pass to `latestText` to wait for a NEWER one. */
export async function markMessages(phone: string): Promise<Set<string>> {
  return new Set((await messagesTo(phone, 20)).map((r) => r.id));
}

/** The text of the newest DELIVERED message of `template` to `phone` (not one of `before`), waiting up to 60 s — a
 *  deadline, never a count of tries: on a loaded host one CLI read can take seconds (DONT-DO #129). */
export async function latestText(phone: string, template: string, before: Set<string> = new Set()): Promise<string> {
  const deadline = Date.now() + 60_000;
  while (Date.now() < deadline) {
    const row = (await messagesTo(phone)).find((r) => r.template === template && r.status === 'DELIVERED'
      && !before.has(r.id));
    if (row) return (await cliRead(['messages-show', row.id])).trim();
    await sleep(500);
  }
  throw new Error(`no DELIVERED ${template} message to the phone ending ${phone.slice(-4)} (is the worker running?)`);
}

/** The 6-digit code of the newest `template` (usually OTP) message to `phone`. */
export async function latestCode(phone: string, template = 'OTP', before?: Set<string>): Promise<string> {
  const text = await latestText(phone, template, before);
  const code = /\b(\d{6})\b/.exec(text)?.[1];
  if (!code) throw new Error(`no 6-digit code in the ${template} message`);
  remember(code);
  return code;
}

/**
 * The link of the newest `template` message to `phone`, as a PATH on the web app (`/join/oni_…`, `/claim-key/oni_…`,
 * `/o#onp_…`) — the harness opens it against its own origin. The token is recorded as a run secret.
 */
export async function latestLink(phone: string, template: string, before?: Set<string>): Promise<string> {
  const text = await latestText(phone, template, before);
  const url = /https?:\/\/[^\s]+/.exec(text)?.[0];
  if (!url) throw new Error(`no link in the ${template} message`);
  const token = /(oni|onp)_[A-Za-z0-9_-]+/.exec(url)?.[0];
  if (token) remember(token);
  const parsed = new URL(url);
  return `${parsed.pathname}${parsed.hash}`;
}

/** Only the token of the newest link (for API-only steps). */
export async function latestToken(phone: string, template: string, before?: Set<string>): Promise<string> {
  const path = await latestLink(phone, template, before);
  const token = /(oni|onp)_[A-Za-z0-9_-]+/.exec(path)?.[0];
  if (!token) throw new Error(`no token in the ${template} link`);
  return token;
}

/**
 * The newest patient link texted to `phone` in ANY message (not one of `before`). Each new link of an order replaces
 * the older ones (one live link per order — backend `orders/patients.py:issue_link`), and corrections and withdrawals
 * text links under their own templates: a journey that needs the order's live link takes the newest of all (D1).
 */
export async function latestPatientLink(phone: string, before: Set<string> = new Set()): Promise<string> {
  const deadline = Date.now() + 60_000;
  while (Date.now() < deadline) {
    const rows = (await messagesTo(phone, 20)).filter((r) => !before.has(r.id));
    // A text still on its way may carry the newest link: wait until every new one was delivered (or failed).
    if (rows.some((r) => r.status !== 'DELIVERED' && r.status !== 'FAILED')) { await sleep(500); continue; }
    for (const row of rows.filter((r) => r.status === 'DELIVERED')) {
      const text = (await cliRead(['messages-show', row.id])).trim();
      const url = /https?:\/\/[^\s]+/.exec(text)?.[0];
      const token = url ? /onp_[A-Za-z0-9_-]+/.exec(url)?.[0] : undefined;
      if (url && token) {
        remember(token);
        const parsed = new URL(url);
        return `${parsed.pathname}${parsed.hash}`;
      }
    }
    await sleep(500);
  }
  throw new Error(`no patient link texted to the phone ending ${phone.slice(-4)}`);
}

