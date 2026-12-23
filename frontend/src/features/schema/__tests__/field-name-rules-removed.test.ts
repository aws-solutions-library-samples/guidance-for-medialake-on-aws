/**
 * Display rules keyed on a field's name are gone: the screens read a field's job and unit
 * from the block and the catalog. No source file under `frontend/src` names the deleted lists
 * and rules, and the six block pointers are not stored keys any more.
 *
 * The names are built from parts so this file does not name them itself.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const join2 = (...parts: string[]) => parts.join('');

/** Identifiers of the deleted name lists and name rules (spec design section 8). */
const DELETED = [
  join2('ROW_ANALYSIS', '_STATUSES'),
  join2('is', 'RowAnalysisStatus'),
  join2('is', 'RowPartKey'),
  join2('APPEARANCE_IDENTITY', '_FIELDS'),
  join2('SPEAKER_IDENTITY', '_FIELDS'),
  join2('RANGE_NAME', '_SEGMENTS'),
  join2('fieldName', 'Segments'),
  join2('reads', 'AsRange'),
  join2('SIZE_KEY', '_RE'),
  join2('is', 'MillisecondKey'),
  join2('is', 'OpaqueKey'),
  join2('numeric', 'Kind'),
  join2('resolvedSpeaker', 'Name'),
  join2('IDENTITY_VALUE', '_LABEL_KEY'),
];

/** The six pointers a block used to store, as stored keys (the entity type read keeps four). */
const POINTER_KEYS = [
  join2('title', '_field'),
  join2('subtitle', '_field'),
  join2('thumbnail', '_field'),
  join2('geo', '_field'),
  join2('color', '_by'),
  join2('confidence', '_field'),
  join2('confidence', 'Field'),
];

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === 'node_modules' ? [] : sourceFiles(path);
    return /\.(ts|tsx|json)$/.test(entry.name) ? [path] : [];
  });
}

describe('display rules keyed by field name', () => {
  // The suite runs from `frontend/`, so `src` is the source tree.
  const files = sourceFiles('src');
  const offenders = (names: string[]) =>
    files.flatMap((file) => {
      const text = readFileSync(file, 'utf8');
      return names.filter((name) => text.includes(name)).map((name) => `${file}: ${name}`);
    });

  it('finds the source tree', () => {
    expect(files.length).toBeGreaterThan(100);
  });

  it('are named by no source file', () => {
    expect(offenders(DELETED)).toEqual([]);
  });

  it('left no static label table in the segment lane code', () => {
    const lane = files.filter((file) => file.includes('segment-metadata'));
    const table = join2('FIELD_LABEL', '_KEYS');
    expect(lane.filter((file) => readFileSync(file, 'utf8').includes(table))).toEqual([]);
  });

  it('left no field name in the marker editor, the embedded labels or the marker feed', () => {
    // Each pair is a file and a fragment that named a field: a multiline rule for one name, a
    // relabel of a file size leaf, and a label written into a payload for the ad break marker.
    const gone: Array<[string, string]> = [
      ['segment-metadata/MarkerEditor.tsx', join2('multiline: name', " === 'notes'")],
      ['embedded/embedded-model.ts', join2('file', '[_-]?size')],
      ['hooks/MarkerBarMarkerFeeds.tsx', join2('payload: { ...item.payload, ', 'label')],
    ];
    const found = gone.filter(([suffix, fragment]) => {
      const file = files.find((candidate) => candidate.endsWith(suffix));
      expect(file, `${suffix} exists`).toBeDefined();
      return readFileSync(file as string, 'utf8').includes(fragment);
    });
    expect(found).toEqual([]);
  });

  it('left no stored pointer key on a block', () => {
    // Test fixtures of other features may use the words as plain data; source files may not.
    const source = files.filter((file) => !file.includes('__tests__'));
    const found = source.flatMap((file) => {
      const text = readFileSync(file, 'utf8');
      return POINTER_KEYS.filter((name) => text.includes(name)).map((name) => `${file}: ${name}`);
    });
    expect(found).toEqual([]);
  });

  it('left no static label key for a payload field name', () => {
    for (const lang of ['en', 'fr']) {
      const assets = JSON.parse(readFileSync(`src/i18n/locales/${lang}/assets.json`, 'utf8')) as {
        DETAIL: { SHELL: { SEGMENTS: Record<string, string> } };
      };
      const segments = Object.keys(assets.DETAIL.SHELL.SEGMENTS).filter((key) =>
        key.startsWith('FIELD_')
      );
      // The two confidence chip labels are prose, not payload field names; the three face id
      // keys were unused before this change and are not label keys of the lanes either.
      expect(segments.filter((key) => !/CONFIDENCE|FACE_ID|FACE_ASSIGNMENT/.test(key))).toEqual([]);
    }
  });
});
