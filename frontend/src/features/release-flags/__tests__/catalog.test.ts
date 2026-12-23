/**
 * The TypeScript catalog mirrors `contracts/release-flags/flags.json`. The JSON is the
 * source; this mirror exists so a flag key is a type. The Python mirror has the same
 * parity test on its side.
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import {
  RELEASE_FLAGS as CATALOG,
  hasReleaseFlags,
  releaseFlagDefault,
  type ReleaseFlagDefinition,
} from '../catalog';

// Read the catalog's literal tuple as a plain list, so the checks below hold for any size.
const RELEASE_FLAGS: readonly ReleaseFlagDefinition[] = CATALOG;

interface JsonFlag {
  key: string;
  default: boolean;
  owner: string;
  removeBy: string;
  description: string;
}

const here = path.dirname(fileURLToPath(import.meta.url));
const catalogPath = path.resolve(here, '../../../../../contracts/release-flags/flags.json');
const json = JSON.parse(readFileSync(catalogPath, 'utf-8')) as { flags: JsonFlag[] };

describe('release flag catalog', () => {
  it('equals contracts/release-flags/flags.json, in the same order', () => {
    expect(RELEASE_FLAGS).toEqual(json.flags);
  });

  it('has unique keys', () => {
    const keys = RELEASE_FLAGS.map((flag) => flag.key);
    expect(new Set(keys).size).toBe(keys.length);
  });

  it('has kebab-case keys of at most 64 characters', () => {
    for (const { key } of RELEASE_FLAGS) {
      expect(key).toMatch(/^[a-z][a-z0-9]*(-[a-z0-9]+)*$/);
      expect(key.length).toBeLessThanOrEqual(64);
    }
  });

  it('has no flag past its remove-by date', () => {
    const today = new Date().toISOString().slice(0, 10);
    const overdue = RELEASE_FLAGS.filter((flag) => flag.removeBy < today).map((flag) => flag.key);
    expect(overdue).toEqual([]);
  });

  it('answers false for a key it does not know', () => {
    expect(releaseFlagDefault('not-in-the-catalog' as never)).toBe(false);
  });

  it('says whether there is any flag to ask the server about', () => {
    expect(hasReleaseFlags()).toBe(RELEASE_FLAGS.length > 0);
    expect(hasReleaseFlags()).toBe(json.flags.length > 0);
  });
});
