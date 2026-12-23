/**
 * Runs the Space sync step once before any test file, so the generated copy in
 * `src/spaces/` exists however vitest was started (`pnpm test:file`, `pnpm exec vitest`, an
 * editor). The package scripts run the same step through their `pre*` hooks; the step leaves
 * identical bytes in place, so running it twice changes nothing.
 */
import { dirname, resolve } from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';
import { syncSpaces } from '../../scripts/sync-spaces.mjs';

export default function setup() {
  const frontendDir = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
  const result = syncSpaces({ repoRoot: resolve(frontendDir, '..'), frontendDir });
  for (const warning of result.warnings) process.stderr.write(`sync-spaces: warning: ${warning}\n`);
}
