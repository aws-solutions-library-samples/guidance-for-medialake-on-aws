/**
 * FieldConfig Discriminated-Union Integrity
 *
 *
 * Every descriptor exported from `FIELD_LIBRARY` (across all
 * categories, including nested `itemSchema` and `fields` children)
 * MUST have a `type` property that is a member of the 25-literal
 * `FieldType` union and MUST NOT be the legacy string `'string'`.
 */

import { describe, expect, test } from 'vitest';
import fc from 'fast-check';

import { FIELD_LIBRARY } from '../services/fieldLibrary';

/**
 * The 25-literal `FieldType` union from
 * `frontend/src/features/workflow-canvas/types/fieldConfig.types.ts`.
 *
 * Defined locally (as a string set) because `FieldType` is a type-only
 * export and cannot be iterated at runtime.
 */
const ALLOWED_FIELD_TYPES: ReadonlySet<string> = new Set([
  // --- Backend-aligned types (stored in node definitions) ---
  'text',
  'textarea',
  'number',
  'select',
  'multiselect',
  'checkbox',
  'slider',
  'color',
  'file',
  'json',
  'code',
  'variable',
  'group',
  'conditional',
  'keyvalue',
  // --- Presentation-only variants (not in backend enum) ---
  'boolean',
  'email',
  'password',
  'url',
  'radio',
  'array',
  'nested-form',
  'date',
  'time',
  'datetime',
]);

interface FieldDescriptorLike {
  type?: unknown;
  itemSchema?: FieldDescriptorLike;
  fields?: FieldDescriptorLike[];
  [key: string]: unknown;
}

/**
 * Recursively walks `FIELD_LIBRARY` and yields every descriptor
 * (i.e. every object with a string `type` discriminator).
 *
 * Traversal rules:
 *  - Any plain object with a string `type` is collected as a descriptor.
 *  - `itemSchema` is followed (array-field children).
 *  - Every element of `fields[]` is followed (nested-form / group / conditional children).
 *  - For non-descriptor wrapper objects (category buckets), every non-array
 *    object value is recursed into.
 *  - Arrays that are NOT `fields[]` are intentionally skipped so we do not
 *    accidentally descend into `SelectFieldConfig.options: FieldOption[]`
 *    (those entries are `{ value, label }` pairs, not descriptors).
 */
function flattenDescriptors(root: unknown): FieldDescriptorLike[] {
  const out: FieldDescriptorLike[] = [];

  const walk = (node: unknown): void => {
    if (node === null || typeof node !== 'object') return;
    if (Array.isArray(node)) return;

    const obj = node as FieldDescriptorLike;
    const isDescriptor = typeof obj.type === 'string';

    if (isDescriptor) {
      out.push(obj);
    }

    // Always follow `itemSchema` (array-field child).
    if (obj.itemSchema && typeof obj.itemSchema === 'object') {
      walk(obj.itemSchema);
    }

    // Always follow every entry of `fields[]` (nested-form / group / conditional children).
    if (Array.isArray(obj.fields)) {
      for (const child of obj.fields) {
        walk(child);
      }
    }

    // For wrapper objects (e.g. the category buckets `common`, `network`, …),
    // descend into their object-valued entries so we reach their descriptors.
    // We deliberately do NOT descend into arrays here — descriptor-bearing
    // arrays (`fields[]`) have already been handled above, and other arrays
    // (`options[]`) hold non-descriptor data.
    if (!isDescriptor) {
      for (const value of Object.values(obj)) {
        if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
          walk(value);
        }
      }
    }
  };

  walk(root);
  return out;
}

const ALL_DESCRIPTORS: readonly FieldDescriptorLike[] = flattenDescriptors(FIELD_LIBRARY);

describe('FIELD_LIBRARY — FieldConfig discriminated-union integrity (P1)', () => {
  test('flattening finds a non-empty set of descriptors', () => {
    expect(ALL_DESCRIPTORS.length).toBeGreaterThan(0);
  });

  test('no descriptor uses the legacy `type: "string"` literal', () => {
    const legacy = ALL_DESCRIPTORS.filter((d) => d.type === 'string');
    expect(legacy).toEqual([]);
  });

  test('every descriptor `type` is a member of the allowed FieldType set', () => {
    const rogue = ALL_DESCRIPTORS.filter(
      (d) => typeof d.type !== 'string' || !ALLOWED_FIELD_TYPES.has(d.type)
    );
    expect(rogue).toEqual([]);
  });

  test('property: random descriptor always has a valid `type` and is never "string"', () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: ALL_DESCRIPTORS.length - 1 }), (idx) => {
        const d = ALL_DESCRIPTORS[idx];
        expect(typeof d.type).toBe('string');
        expect(ALLOWED_FIELD_TYPES.has(d.type as string)).toBe(true);
        expect(d.type).not.toBe('string');
      }),
      { numRuns: 100 }
    );
  });
});
