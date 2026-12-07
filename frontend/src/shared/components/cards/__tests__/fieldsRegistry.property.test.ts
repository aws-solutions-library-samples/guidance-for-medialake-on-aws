/**
 * Field registry — resolveVisibleFields + omit-empty property tests.
 *
 *
 * Validates:
 * 1. resolveVisibleFields preserves preference order, drops unknown ids,
 *    and enforces applicableTo for every asset type
 * 2. Omit-empty: accessors return undefined for empty values (never '')
 *    so no field can render a dangling label
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import {
  FIELD_REGISTRY,
  DEFAULT_ASSET_FIELD_ORDER,
  resolveVisibleFields,
  isMetadataFieldId,
  type MetadataFieldId,
} from '../fields/registry';
import type { AssetCardData } from '../types';
import type { AssetType } from '@/features/asset-detail/types/asset.types';

const ASSET_TYPES: AssetType[] = [
  'video',
  'audio',
  'image',
  '3d',
  'pdf',
  'cad',
  'vector',
  'code',
  'archive',
  'document',
  'unknown',
];

const fieldIdArb = fc.constantFrom(...DEFAULT_ASSET_FIELD_ORDER);
const assetTypeArb = fc.constantFrom(...ASSET_TYPES);

/** Preference lists: valid ids mixed with junk strings, possible duplicates. */
const prefsArb = fc.array(fc.oneof(fieldIdArb, fc.string({ minLength: 1, maxLength: 12 })), {
  maxLength: 20,
});

describe('resolveVisibleFields', () => {
  it('output ⊆ registry, applicableTo enforced, order preserved (property)', () => {
    fc.assert(
      fc.property(prefsArb, assetTypeArb, (prefs, type) => {
        const resolved = resolveVisibleFields(prefs, type);

        // Every output is a registry definition applicable to the type.
        for (const def of resolved) {
          expect(isMetadataFieldId(def.id)).toBe(true);
          if (def.applicableTo) {
            expect(def.applicableTo).toContain(type);
          }
        }

        // Order is preserved: the output ids appear in prefs order.
        const outputIds = resolved.map((d) => d.id);
        const expected = prefs.filter(
          (id): id is MetadataFieldId =>
            isMetadataFieldId(id) &&
            (!FIELD_REGISTRY[id].applicableTo || FIELD_REGISTRY[id].applicableTo.includes(type))
        );
        expect(outputIds).toEqual(expected);
      }),
      { numRuns: 300 }
    );
  });

  it('dimensions/duration are excluded for non-applicable types', () => {
    expect(resolveVisibleFields(['dimensions', 'duration'], 'document')).toEqual([]);
    expect(resolveVisibleFields(['dimensions', 'duration'], 'video').map((d) => d.id)).toEqual([
      'dimensions',
      'duration',
    ]);
    expect(resolveVisibleFields(['duration'], 'image')).toEqual([]);
  });
});

describe('omit-empty accessors', () => {
  const emptyData: AssetCardData = {
    id: 'a-1',
    filename: 'file.bin',
    fileType: 'File',
    dateCreated: '',
    dateModified: '',
    type: 'unknown',
    tags: [],
  };

  it('accessors yield undefined (or empty string) for absent values — never a phantom value', () => {
    // Fields with no data must not produce renderable values.
    expect(FIELD_REGISTRY.fileSize.accessor(emptyData)).toBeUndefined();
    expect(FIELD_REGISTRY.dimensions.accessor(emptyData)).toBeUndefined();
    expect(FIELD_REGISTRY.duration.accessor(emptyData)).toBeUndefined();
    expect(FIELD_REGISTRY.description.accessor(emptyData)).toBeUndefined();
    expect(FIELD_REGISTRY.owner.accessor(emptyData)).toBeUndefined();
    // Empty tag arrays collapse to undefined (no empty chip row).
    expect(FIELD_REGISTRY.tags.accessor(emptyData)).toBeUndefined();
  });

  it('accessors surface present values verbatim (property)', () => {
    fc.assert(
      fc.property(
        fc.string({ minLength: 1, maxLength: 30 }),
        fc.array(fc.string({ minLength: 1, maxLength: 10 }), { minLength: 1, maxLength: 5 }),
        (value, tags) => {
          const data: AssetCardData = {
            ...emptyData,
            fileSize: value,
            dimensions: value,
            duration: value,
            description: value,
            owner: { id: 'u', name: value },
            tags,
          };
          expect(FIELD_REGISTRY.fileSize.accessor(data)).toBe(value);
          expect(FIELD_REGISTRY.dimensions.accessor(data)).toBe(value);
          expect(FIELD_REGISTRY.duration.accessor(data)).toBe(value);
          expect(FIELD_REGISTRY.description.accessor(data)).toBe(value);
          expect(FIELD_REGISTRY.owner.accessor(data)).toBe(value);
          expect(FIELD_REGISTRY.tags.accessor(data)).toEqual(tags);
        }
      ),
      { numRuns: 100 }
    );
  });
});
