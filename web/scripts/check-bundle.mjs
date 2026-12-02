#!/usr/bin/env node
// The patient pages (/o) must load ≤ 150 KB of gzipped JavaScript on a phone (plan W-5).
// Counts the entry chunk and the `patient` area chunk with every chunk they import statically, each once.
// Usage: node scripts/check-bundle.mjs <dist folder>   (needs build.manifest: true)
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { gzipSync } from 'node:zlib';

const BUDGET_KB = 150;
const PATIENT_CHUNK = /^src\/areas\/patient\//;

const dist = process.argv[2];
const manifestPath = dist && join(dist, '.vite', 'manifest.json');
if (!manifestPath || !existsSync(manifestPath)) {
  process.stderr.write('usage: check-bundle.mjs <dist folder with .vite/manifest.json> — run `npm run build` first\n');
  process.exit(2);
}
const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));

const entries = Object.entries(manifest).filter(([, c]) => c.isEntry).map(([k]) => k);
const patient = Object.entries(manifest).filter(([k, c]) => c.isDynamicEntry && PATIENT_CHUNK.test(k)).map(([k]) => k);
if (entries.length === 0) {
  process.stdout.write('check-bundle: no entry chunk in the manifest\n');
  process.exit(1);
}
if (patient.length === 0) {
  process.stdout.write('check-bundle: no patient chunk (src/areas/patient/…) in the build — the /o pages must be their own lazy chunk\n');
  process.exit(1);
}

const seen = new Set();
const visit = (key) => {
  if (seen.has(key) || !manifest[key]) return;
  seen.add(key);
  for (const dep of manifest[key].imports ?? []) visit(dep);
};
for (const key of [...entries, ...patient]) visit(key);

let bytes = 0;
for (const key of seen) {
  const file = manifest[key].file;
  if (file.endsWith('.js')) bytes += gzipSync(readFileSync(join(dist, file))).length;
}
const kb = Math.round((bytes / 1024) * 10) / 10;
const ok = kb <= BUDGET_KB;
process.stdout.write(`patient bundle: ${kb} KB ${ok ? '≤' : '>'} ${BUDGET_KB} KB (gzip, ${seen.size} chunks)\n`);
process.exit(ok ? 0 : 1);
