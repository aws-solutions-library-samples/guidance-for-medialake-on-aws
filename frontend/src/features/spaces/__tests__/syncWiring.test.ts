/**
 * The sync step is wired before dev, build, type-check, lint and every test script, the
 * generated copy is git-ignored, and Tailwind scans it.
 */
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const FRONTEND = join(dirname(fileURLToPath(import.meta.url)), '../../../..');
const REPO = join(FRONTEND, '..');
const scripts: Record<string, string> = JSON.parse(
  readFileSync(join(FRONTEND, 'package.json'), 'utf8')
).scripts;

const SYNC = 'node scripts/sync-spaces.mjs';
const WIRED = [
  'dev',
  'dev:profile',
  'build',
  'build:full',
  'typecheck',
  'typecheck:full',
  'lint',
  'lint:fix',
  'lint:full',
  'test',
  'test:run',
  'test:fast',
  'test:file',
  'test:dir',
  'test:related',
  'test:full',
  'test:watch',
  'test:ui',
  'test:coverage',
];

describe('sync wiring', () => {
  it.each(WIRED)('runs the sync before %s, calling node directly (no nested pnpm)', (name) => {
    expect(scripts[name], `script ${name} exists`).toBeTruthy();
    expect(scripts[`pre${name}`]).toBe(SYNC);
  });

  it.each(['build', 'build:full'])(
    'type-checks the application and the Spaces before %s bundles (the deploy runs pnpm run build)',
    (name) => {
      // `tsc` first, then the bundler: a type error in a Space fails the deploy build.
      const parts = scripts[name].split('&&').map((p) => p.trim());
      expect(parts).toHaveLength(2);
      expect(parts[0]).toMatch(/(^|\s)tsc --noEmit -p tsconfig\.build\.json$/);
      expect(parts[1]).toMatch(/(^|\s)vite build$/);
    }
  );

  it('keeps the sync as the only prebuild step, ahead of the type-check', () => {
    expect(scripts.prebuild).toBe(SYNC);
  });

  it('git-ignores the generated copy', () => {
    const out = execFileSync('git', ['check-ignore', 'frontend/src/spaces/agents/x.ts'], {
      cwd: REPO,
      encoding: 'utf8',
    });
    expect(out.trim()).toBe('frontend/src/spaces/agents/x.ts');
  });

  it('tells Tailwind to scan the generated copy', () => {
    expect(readFileSync(join(FRONTEND, 'src/index.css'), 'utf8')).toMatch(
      /^@source "\.\/spaces";$/m
    );
  });

  it('the sync script imports Node.js built-ins only (synth may run it with no install)', () => {
    const source = readFileSync(join(FRONTEND, 'scripts/sync-spaces.mjs'), 'utf8');
    const specifiers = [
      ...source.matchAll(/\bfrom\s+['"]([^'"]+)['"]/g),
      ...source.matchAll(/\bimport\s*\(\s*['"]([^'"]+)['"]/g),
      ...source.matchAll(/\bimport\s+['"]([^'"]+)['"]/g),
      ...source.matchAll(/\brequire\s*\(\s*['"]([^'"]+)['"]/g),
    ].map((m) => m[1]);
    expect(specifiers.length).toBeGreaterThan(0);
    expect(specifiers.filter((s) => !s.startsWith('node:'))).toEqual([]);
  });

  it('runs the sync before any vitest run, however it was started', () => {
    expect(readFileSync(join(FRONTEND, 'vitest.config.ts'), 'utf8')).toContain(
      "globalSetup: ['./src/test/globalSetup.ts']"
    );
  });
});
