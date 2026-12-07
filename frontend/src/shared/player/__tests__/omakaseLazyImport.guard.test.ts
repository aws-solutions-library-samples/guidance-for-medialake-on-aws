/**
 * Guardrail: `@byomakase/omakase-player` is loaded lazily, never statically.
 *
 * The player bundle (~4 MB, plus hls.js ~1.3 MB) is pulled in on demand by
 * `useOmakasePlayer` via `import()`. A single static VALUE import anywhere in
 * code reachable from the app shell — even for a two-string enum — makes it a
 * static dependency, and Rollup then hoists `import "./vendor-omakase-*.js"`
 * into the entry and every route chunk, so every page load pays for the video
 * player. Type-only imports are erased and are fine. Stylesheet imports are
 * fine in the lazily-loaded player components that own them.
 */

import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { globSync } from 'glob';
import path from 'node:path';

// This file lives in frontend/src/shared/player/__tests__ → up 3 → frontend/src.
const SRC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');

/** Static `import … from '@byomakase/omakase-player'` that is not `import type`. */
const VALUE_IMPORT = /^\s*import\s+(?!type\b)[^;]*?from\s+['"]@byomakase\/omakase-player['"]/m;
/** Bare side-effect import of the JS module (not the stylesheet). */
const BARE_IMPORT = /^\s*import\s+['"]@byomakase\/omakase-player['"]/m;

describe('omakase-player is never statically imported', () => {
  it('has no static value imports in application code', () => {
    const files = globSync('**/*.{ts,tsx}', {
      cwd: SRC,
      ignore: ['**/__tests__/**', '**/*.test.*', '**/*.stories.*', 'test/**'],
    });
    const offenders = files.filter((file) => {
      const text = readFileSync(path.join(SRC, file), 'utf8');
      return VALUE_IMPORT.test(text) || BARE_IMPORT.test(text);
    });
    expect(offenders).toEqual([]);
  });
});
