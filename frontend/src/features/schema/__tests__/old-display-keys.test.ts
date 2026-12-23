/**
 * The two lists the first build added are gone: one ordered list of `{name, show}` replaced
 * them, with no reader for the old keys. No source file under `frontend/src` names them.
 *
 * The names are built from parts so this file does not name them itself.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const OLD_KEYS = [
  ['collapsed', 'Fields'].join(''),
  ['field', 'Order'].join(''),
  ['collapsed', '_fields'].join(''),
  ['field', '_order'].join(''),
];

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === 'node_modules' ? [] : sourceFiles(path);
    return /\.(ts|tsx|json)$/.test(entry.name) ? [path] : [];
  });
}

describe('the old display keys', () => {
  it('are named by no source file', () => {
    // The suite runs from `frontend/`, so `src` is the source tree.
    const files = sourceFiles('src');
    expect(files.length).toBeGreaterThan(100);
    const offenders = files.filter((file) => {
      const text = readFileSync(file, 'utf8');
      return OLD_KEYS.some((key) => text.includes(key));
    });
    expect(offenders).toEqual([]);
  });
});
