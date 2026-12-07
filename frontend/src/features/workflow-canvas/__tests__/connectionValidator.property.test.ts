/**
 * Connection Validator Property Tests
 *
 * Property-based tests for the type compatibility logic in connectionValidator.
 * Uses fast-check to verify universal properties across all valid data types.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import {
  pairCompatible,
  areTypesCompatible,
  SUPERTYPE_MAP,
  RESTRICTED_TYPES,
} from '../utils/connectionValidator';

// Generators

/** Canonical data types from the design document. */
const ALL_TYPES = [
  'any',
  'trigger',
  'error',
  'media',
  'image',
  'video',
  'audio',
  'file',
  'text',
  'json',
  'data',
  'vector',
] as const;

/** Arbitrary that picks a single canonical data type. */
const dataTypeArb = fc.constantFrom(...ALL_TYPES);

/** Arbitrary that generates a non-empty array of canonical data types (1–4 elements). */
const dataTypeArrayArb = fc.array(dataTypeArb, { minLength: 1, maxLength: 4 });

/** Media subtypes that are children of the 'media' supertype. */
const mediaSubtypes = ['image', 'video', 'audio'] as const;
const mediaSubtypeArb = fc.constantFrom(...mediaSubtypes);

/** Restricted types: trigger and error. */
const restrictedTypeArb = fc.constantFrom('trigger', 'error');

/** Non-restricted, non-any, non-media-related types for isolation tests. */
const plainTypes = ['file', 'text', 'json', 'data', 'vector'] as const;
const plainTypeArb = fc.constantFrom(...plainTypes);

/** Types that are NOT 'any' and NOT the same restricted type — used for restricted isolation. */
const nonAnyNonSelfTypeArb = (self: string) => dataTypeArb.filter((t) => t !== 'any' && t !== self);

/** Distinct pair of media subtypes (e.g., image vs audio). */
const distinctMediaSubtypePairArb = fc
  .tuple(mediaSubtypeArb, mediaSubtypeArb)
  .filter(([a, b]) => a !== b);

// Property Tests

describe('Connection Validator Property Tests', () => {
  // Type Compatibility Reflexivity
  describe('Type Compatibility Reflexivity', () => {
    /**
     * Every type is compatible with itself.
     * pairCompatible(t, t) === true for all canonical types.
     */
    it('pairCompatible(t, t) is true for every canonical type', () => {
      fc.assert(
        fc.property(dataTypeArb, (t) => {
          expect(pairCompatible(t, t)).toBe(true);
        }),
        { numRuns: 200 }
      );
    });

    it('areTypesCompatible([t], [t]) is true for every canonical type', () => {
      fc.assert(
        fc.property(dataTypeArb, (t) => {
          expect(areTypesCompatible([t], [t])).toBe(true);
        }),
        { numRuns: 200 }
      );
    });
  });

  // Universal 'any' Compatibility
  describe('Universal any Compatibility', () => {
    /**
     * ['any'] is compatible with any type array.
     * areTypesCompatible(['any'], types) === true for all non-empty type arrays.
     */
    it('areTypesCompatible(["any"], types) is true for any non-empty type array', () => {
      fc.assert(
        fc.property(dataTypeArrayArb, (types) => {
          expect(areTypesCompatible(['any'], types)).toBe(true);
        }),
        { numRuns: 200 }
      );
    });

    it('areTypesCompatible(types, ["any"]) is true for any non-empty type array', () => {
      fc.assert(
        fc.property(dataTypeArrayArb, (types) => {
          expect(areTypesCompatible(types, ['any'])).toBe(true);
        }),
        { numRuns: 200 }
      );
    });

    it('pairCompatible("any", t) is true for every canonical type', () => {
      fc.assert(
        fc.property(dataTypeArb, (t) => {
          expect(pairCompatible('any', t)).toBe(true);
        }),
        { numRuns: 200 }
      );
    });

    it('pairCompatible(t, "any") is true for every canonical type', () => {
      fc.assert(
        fc.property(dataTypeArb, (t) => {
          expect(pairCompatible(t, 'any')).toBe(true);
        }),
        { numRuns: 200 }
      );
    });
  });

  // Supertype Symmetry
  describe('Supertype Symmetry', () => {
    /**
     * media ↔ image/video/audio is bidirectional.
     * pairCompatible('media', subtype) === pairCompatible(subtype, 'media') === true.
     */
    it('media → subtype is compatible', () => {
      fc.assert(
        fc.property(mediaSubtypeArb, (subtype) => {
          expect(pairCompatible('media', subtype)).toBe(true);
        }),
        { numRuns: 100 }
      );
    });

    it('subtype → media is compatible', () => {
      fc.assert(
        fc.property(mediaSubtypeArb, (subtype) => {
          expect(pairCompatible(subtype, 'media')).toBe(true);
        }),
        { numRuns: 100 }
      );
    });

    it('media ↔ subtype is symmetric', () => {
      fc.assert(
        fc.property(mediaSubtypeArb, (subtype) => {
          expect(pairCompatible('media', subtype)).toBe(pairCompatible(subtype, 'media'));
        }),
        { numRuns: 100 }
      );
    });

    it('SUPERTYPE_MAP contains all expected media subtypes', () => {
      expect(SUPERTYPE_MAP['media']).toBeDefined();
      for (const subtype of mediaSubtypes) {
        expect(SUPERTYPE_MAP['media'].has(subtype)).toBe(true);
      }
    });
  });

  // Restricted Type Isolation
  describe('Restricted Type Isolation', () => {
    /**
     * trigger/error only match self or any.
     * For any restricted type r and any type t where t !== r and t !== 'any',
     * pairCompatible(r, t) === false.
     */
    it('restricted type as source rejects non-self, non-any targets', () => {
      fc.assert(
        fc.property(restrictedTypeArb, (restricted) => {
          fc.assert(
            fc.property(nonAnyNonSelfTypeArb(restricted), (other) => {
              expect(pairCompatible(restricted, other)).toBe(false);
            }),
            { numRuns: 100 }
          );
        }),
        { numRuns: 100 }
      );
    });

    it('restricted type as target rejects non-self, non-any sources', () => {
      fc.assert(
        fc.property(restrictedTypeArb, (restricted) => {
          fc.assert(
            fc.property(nonAnyNonSelfTypeArb(restricted), (other) => {
              expect(pairCompatible(other, restricted)).toBe(false);
            }),
            { numRuns: 100 }
          );
        }),
        { numRuns: 100 }
      );
    });

    it('RESTRICTED_TYPES contains trigger and error', () => {
      expect(RESTRICTED_TYPES.has('trigger')).toBe(true);
      expect(RESTRICTED_TYPES.has('error')).toBe(true);
    });

    it('restricted types are compatible with themselves', () => {
      fc.assert(
        fc.property(restrictedTypeArb, (restricted) => {
          expect(pairCompatible(restricted, restricted)).toBe(true);
        }),
        { numRuns: 100 }
      );
    });

    it('restricted types are compatible with any', () => {
      fc.assert(
        fc.property(restrictedTypeArb, (restricted) => {
          expect(pairCompatible(restricted, 'any')).toBe(true);
          expect(pairCompatible('any', restricted)).toBe(true);
        }),
        { numRuns: 100 }
      );
    });
  });

  // Sibling Incompatibility
  describe('Sibling Incompatibility', () => {
    /**
     * Distinct media subtypes are incompatible with each other.
     * pairCompatible(image, audio) === false, etc.
     */
    it('distinct media subtypes are incompatible', () => {
      fc.assert(
        fc.property(distinctMediaSubtypePairArb, ([a, b]) => {
          expect(pairCompatible(a, b)).toBe(false);
        }),
        { numRuns: 100 }
      );
    });

    it('distinct plain types are incompatible', () => {
      fc.assert(
        fc.property(
          fc.tuple(plainTypeArb, plainTypeArb).filter(([a, b]) => a !== b),
          ([a, b]) => {
            expect(pairCompatible(a, b)).toBe(false);
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  // Empty Array Backward Compatibility
  describe('Empty Array Backward Compatibility', () => {
    /**
     * Empty arrays are treated as ['any'] for backward compatibility.
     * areTypesCompatible([], types) === areTypesCompatible(['any'], types)
     */
    it('empty source array behaves like ["any"]', () => {
      fc.assert(
        fc.property(dataTypeArrayArb, (targetTypes) => {
          expect(areTypesCompatible([], targetTypes)).toBe(
            areTypesCompatible(['any'], targetTypes)
          );
        }),
        { numRuns: 200 }
      );
    });

    it('empty target array behaves like ["any"]', () => {
      fc.assert(
        fc.property(dataTypeArrayArb, (sourceTypes) => {
          expect(areTypesCompatible(sourceTypes, [])).toBe(
            areTypesCompatible(sourceTypes, ['any'])
          );
        }),
        { numRuns: 200 }
      );
    });

    it('both empty arrays are compatible (treated as ["any"] vs ["any"])', () => {
      expect(areTypesCompatible([], [])).toBe(true);
    });

    it('empty array is compatible with any single type', () => {
      fc.assert(
        fc.property(dataTypeArb, (t) => {
          expect(areTypesCompatible([], [t])).toBe(true);
          expect(areTypesCompatible([t], [])).toBe(true);
        }),
        { numRuns: 200 }
      );
    });
  });

  // Pipeline-System-Implementation spec: P-TYPE-1 … P-TYPE-6
  //
  // The `pipeline-system-implementation` spec re-states connection-validator
  // requirements under clauses R8.4 … R8.9 and names the corresponding
  // correctness properties P-TYPE-1 … P-TYPE-6. The blocks below bind those
  // identifiers to executable tests so the requirement annotations resolve.

  describe('any universal compatibility', () => {
    /**
     * For any canonical type `t`, `areTypesCompatible(['any'], [t])` and
     * `areTypesCompatible([t], ['any'])` both return `true`.
     *
     */
    it("areTypesCompatible(['any'], [t]) is true for every canonical type", () => {
      fc.assert(
        fc.property(dataTypeArb, (t) => {
          expect(areTypesCompatible(['any'], [t])).toBe(true);
        }),
        { numRuns: 200 }
      );
    });

    it("areTypesCompatible([t], ['any']) is true for every canonical type", () => {
      fc.assert(
        fc.property(dataTypeArb, (t) => {
          expect(areTypesCompatible([t], ['any'])).toBe(true);
        }),
        { numRuns: 200 }
      );
    });
  });

  describe('exact-match compatibility', () => {
    /**
     * For any canonical type `t`, `areTypesCompatible([t], [t])` returns true.
     *
     */
    it('areTypesCompatible([t], [t]) is true for every canonical type', () => {
      fc.assert(
        fc.property(dataTypeArb, (t) => {
          expect(areTypesCompatible([t], [t])).toBe(true);
        }),
        { numRuns: 200 }
      );
    });
  });

  describe('media supertype bidirectional', () => {
    /**
     * `areTypesCompatible(['media'], ['image'|'video'|'audio'])` and the
     * reverse both return true.
     *
     */
    it("areTypesCompatible(['media'], [subtype]) is true for every media subtype", () => {
      fc.assert(
        fc.property(mediaSubtypeArb, (subtype) => {
          expect(areTypesCompatible(['media'], [subtype])).toBe(true);
        }),
        { numRuns: 100 }
      );
    });

    it("areTypesCompatible([subtype], ['media']) is true for every media subtype", () => {
      fc.assert(
        fc.property(mediaSubtypeArb, (subtype) => {
          expect(areTypesCompatible([subtype], ['media'])).toBe(true);
        }),
        { numRuns: 100 }
      );
    });
  });

  describe('trigger restriction', () => {
    /**
     * `areTypesCompatible(['trigger'], [t])` returns true only when
     * `t ∈ {trigger, any}`.
     *
     */
    it("areTypesCompatible(['trigger'], [t]) is true iff t ∈ {trigger, any}", () => {
      fc.assert(
        fc.property(dataTypeArb, (t) => {
          const expected = t === 'trigger' || t === 'any';
          expect(areTypesCompatible(['trigger'], [t])).toBe(expected);
        }),
        { numRuns: 300 }
      );
    });

    it("areTypesCompatible([t], ['trigger']) is true iff t ∈ {trigger, any}", () => {
      fc.assert(
        fc.property(dataTypeArb, (t) => {
          const expected = t === 'trigger' || t === 'any';
          expect(areTypesCompatible([t], ['trigger'])).toBe(expected);
        }),
        { numRuns: 300 }
      );
    });
  });

  describe('error restriction', () => {
    /**
     * `areTypesCompatible(['error'], [t])` returns true only when
     * `t ∈ {error, any}`.
     *
     */
    it("areTypesCompatible(['error'], [t]) is true iff t ∈ {error, any}", () => {
      fc.assert(
        fc.property(dataTypeArb, (t) => {
          const expected = t === 'error' || t === 'any';
          expect(areTypesCompatible(['error'], [t])).toBe(expected);
        }),
        { numRuns: 300 }
      );
    });

    it("areTypesCompatible([t], ['error']) is true iff t ∈ {error, any}", () => {
      fc.assert(
        fc.property(dataTypeArb, (t) => {
          const expected = t === 'error' || t === 'any';
          expect(areTypesCompatible([t], ['error'])).toBe(expected);
        }),
        { numRuns: 300 }
      );
    });
  });

  describe('media sibling rejection', () => {
    /**
     * Distinct media sibling pairs are always incompatible:
     * image ↔ audio, image ↔ video, audio ↔ video.
     *
     */
    it('every distinct media sibling pair is incompatible', () => {
      fc.assert(
        fc.property(distinctMediaSubtypePairArb, ([a, b]) => {
          expect(areTypesCompatible([a], [b])).toBe(false);
          expect(areTypesCompatible([b], [a])).toBe(false);
        }),
        { numRuns: 100 }
      );
    });

    it('all three canonical sibling pairs are enumerated and reject', () => {
      // Enumerated check as a safety net for the property above.
      const pairs: Array<[string, string]> = [
        ['image', 'audio'],
        ['image', 'video'],
        ['audio', 'video'],
      ];
      for (const [a, b] of pairs) {
        expect(areTypesCompatible([a], [b])).toBe(false);
        expect(areTypesCompatible([b], [a])).toBe(false);
      }
    });
  });
});
