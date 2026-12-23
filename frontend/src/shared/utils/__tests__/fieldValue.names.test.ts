/**
 * The formatter reads a field's catalog type and unit and nothing else: every rule keyed on a
 * field's name is gone from `fieldValue.ts` and from the callers that used to lean on it.
 *
 * The names are built from parts so this file does not name them itself.
 */
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const DELETED = [
  ['normalize', 'Key'],
  ['MS_KEY', '_RE'],
  ['MS_CAMEL', '_KEY_RE'],
  ['is', 'MillisecondKey'],
  ['numeric', 'Kind'],
  ['is', 'OpaqueKey'],
  ['SIZE_KEY', '_RE'],
].map((parts) => parts.join(''));

const SOURCES = [
  'src/shared/utils/fieldValue.ts',
  'src/features/asset-detail/components/panels/files/deck-utils.ts',
  'src/features/asset-detail/components/panels/files/technical-model.ts',
  'src/features/asset-detail/components/panels/embedded/embedded-model.ts',
  'src/features/asset-detail/components/panels/asset-metadata/metadata-model.ts',
];

describe('the field value formatter', () => {
  it.each(SOURCES)('%s names no deleted name rule', (file) => {
    // The suite runs from `frontend/`.
    const text = readFileSync(file, 'utf8');
    expect(DELETED.filter((name) => text.includes(name))).toEqual([]);
  });

  it('does not take a field name', () => {
    const text = readFileSync('src/shared/utils/fieldValue.ts', 'utf8');
    expect(text).not.toMatch(/export function formatFieldValue\(value: unknown, key/);
    expect(text).not.toMatch(/export function formatFieldNumber\(value: number, key/);
    expect(text).not.toMatch(/export function coerceFieldNumber\(value: unknown, key/);
  });
});
