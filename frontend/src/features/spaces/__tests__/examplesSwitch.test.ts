/**
 * The examples switch on the real `extensions/spaces` folder: with examples left out neither
 * example (the starter, feed-triage) lands in the generated copy, so neither is in the
 * registry, the build or the launcher; with them in, both do. First-party ids only.
 */
import { mkdirSync, mkdtempSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { syncSpaces } from '../../../../scripts/sync-spaces.mjs';

const REPO = join(dirname(fileURLToPath(import.meta.url)), '../../../../..');
let frontend: string;
beforeEach(() => {
  frontend = mkdtempSync(join(tmpdir(), 'examples-switch-'));
  mkdirSync(join(frontend, 'src'));
});
afterEach(() => rmSync(frontend, { recursive: true, force: true }));

const built = () => readdirSync(join(frontend, 'src', 'spaces')).sort();

describe('the examples switch on the real Spaces', () => {
  it('leaves both examples out when asked', () => {
    syncSpaces({ repoRoot: REPO, frontendDir: frontend, excludeExamples: true });
    expect(built()).not.toContain('starter');
    expect(built()).not.toContain('feed-triage');
    expect(built()).toEqual(expect.arrayContaining(['agents', 'console']));
  });

  it('keeps both examples when not asked', () => {
    syncSpaces({ repoRoot: REPO, frontendDir: frontend, excludeExamples: false });
    expect(built()).toEqual(
      expect.arrayContaining(['agents', 'console', 'feed-triage', 'starter'])
    );
  });
});
