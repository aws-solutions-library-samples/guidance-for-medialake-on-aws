/**
 * Dynamic Output Engine Property Tests
 *
 * Property-based tests for the dynamic output recomputation logic and
 * handle name sanitization in dynamicOutputs.
 * Uses fast-check to verify universal properties across all valid inputs.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { sanitizeName, recomputeDynamicOutputs, DynamicOutputSpec } from '../utils/dynamicOutputs';

// Generators

/** Arbitrary for maxOutputs in range [1, 20]. */
const maxOutputsArb = fc.integer({ min: 1, max: 20 });

/** Arbitrary for a field-driven DynamicOutputSpec with configurable maxOutputs. */
/* eslint-disable @typescript-eslint/no-unused-vars */
// @ts-expect-error -- reserved for future property tests
const _fieldDrivenSpecArb = (maxOutputs: number): fc.Arbitrary<DynamicOutputSpec> =>
  fc.record({
    enabled: fc.constant(true),
    mode: fc.constant('field_driven' as const),
    sourceField: fc.constant('cases'),
    outputTemplate: fc.constant({
      namePrefix: 'case_',
      nameFrom: 'value',
      types: ['any'],
      labelFrom: 'label',
    }),
    minOutputs: fc.constant(0),
    maxOutputs: fc.constant(maxOutputs),
    staticOutputs: fc.constant(['default']),
  });

/** Arbitrary for a single case item with a valid value and label. */
const caseItemArb = fc.record({
  value: fc
    .array(
      fc.constantFrom(
        ...'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'.split('')
      ),
      { minLength: 1, maxLength: 16 }
    )
    .map((chars) => chars.join('')),
  label: fc
    .array(fc.constantFrom(...'abcdefghijklmnopqrstuvwxyz '.split('')), {
      minLength: 1,
      maxLength: 32,
    })
    .map((chars) => chars.join('')),
});

/** Arbitrary for an array of case items (0–30 items). */
const caseArrayArb = fc.array(caseItemArb, { minLength: 0, maxLength: 30 });

/** Arbitrary for a count-driven DynamicOutputSpec with configurable maxOutputs. */

// @ts-expect-error -- reserved for future property tests
const _countDrivenSpecArb = (maxOutputs: number): fc.Arbitrary<DynamicOutputSpec> =>
  fc.record({
    enabled: fc.constant(true),
    mode: fc.constant('count_driven' as const),
    sourceField: fc.constant('branch_count'),
    outputTemplate: fc.constant({
      namePrefix: 'branch_',
      namePattern: 'branch_{index}',
      types: ['any'],
      labelPattern: 'Branch {index}',
    }),
    minOutputs: fc.constant(0),
    maxOutputs: fc.constant(maxOutputs),
    staticOutputs: fc.constant([]),
  });
/* eslint-enable @typescript-eslint/no-unused-vars */

/** Arbitrary for count values (0–50). */
const countValueArb = fc.integer({ min: 0, max: 50 });

/** Regex for valid sanitized handle names. */
const SANITIZED_PATTERN = /^[a-z0-9_-]{0,32}$/;

/**
 * Arbitrary for random strings including unicode, special chars, and long strings.
 * Used to test sanitizeName robustness.
 */
const rawStringArb = fc.oneof(
  fc
    .array(fc.constantFrom(...'abcABC123!@#$%^&*() \t\n/\\"\'<>?.,;=+~`|{}[]'.split('')), {
      minLength: 0,
      maxLength: 64,
    })
    .map((chars) => chars.join('')),
  fc
    .array(
      fc.constantFrom(
        '!',
        '@',
        '#',
        '$',
        '%',
        '^',
        '&',
        '*',
        '(',
        ')',
        ' ',
        '\t',
        '\n',
        '/',
        '\\',
        '"',
        "'",
        '<',
        '>',
        '?',
        '.',
        ',',
        ':',
        ';',
        '=',
        '+',
        '~',
        '`',
        '|',
        '{',
        '}',
        '[',
        ']'
      ),
      { minLength: 1, maxLength: 40 }
    )
    .map((chars) => chars.join('')),
  fc.constant(''),
  fc.constant('A'.repeat(100)),
  fc.constant('Hello World! @#$%'),
  fc.constant('---___---'),
  fc.constant('_leading'),
  fc.constant('trailing_'),
  fc.constant('-leading-hyphen'),
  fc.constant('trailing-hyphen-'),
  fc.constant('MiXeD CaSe 123'),
  fc.constant('ALLCAPS'),
  fc.constant('a'.repeat(50))
);

// Property Tests

describe('Dynamic Output Engine Property Tests', () => {
  // Dynamic Output Bounds
  describe('Dynamic Output Bounds', () => {
    /**
     * For any DynamicOutputSpec and any field configuration,
     * 0 <= recomputeDynamicOutputs(spec, config).length <= spec.maxOutputs.
     * Dynamic output count is always bounded.
     */
    it('field_driven: output count is in [0, spec.maxOutputs] for varying array lengths', () => {
      fc.assert(
        fc.property(maxOutputsArb, caseArrayArb, (maxOutputs, cases) => {
          const spec: DynamicOutputSpec = {
            enabled: true,
            mode: 'field_driven',
            sourceField: 'cases',
            outputTemplate: {
              namePrefix: 'case_',
              nameFrom: 'value',
              types: ['any'],
              labelFrom: 'label',
            },
            minOutputs: 0,
            maxOutputs,
            staticOutputs: ['default'],
          };

          const outputs = recomputeDynamicOutputs(spec, { cases });

          expect(outputs.length).toBeGreaterThanOrEqual(0);
          expect(outputs.length).toBeLessThanOrEqual(maxOutputs);
        }),
        { numRuns: 200 }
      );
    });

    it('count_driven: output count is in [0, spec.maxOutputs] for varying counts', () => {
      fc.assert(
        fc.property(maxOutputsArb, countValueArb, (maxOutputs, count) => {
          const spec: DynamicOutputSpec = {
            enabled: true,
            mode: 'count_driven',
            sourceField: 'branch_count',
            outputTemplate: {
              namePrefix: 'branch_',
              namePattern: 'branch_{index}',
              types: ['any'],
              labelPattern: 'Branch {index}',
            },
            minOutputs: 0,
            maxOutputs,
            staticOutputs: [],
          };

          const outputs = recomputeDynamicOutputs(spec, {
            branch_count: count,
          });

          expect(outputs.length).toBeGreaterThanOrEqual(0);
          expect(outputs.length).toBeLessThanOrEqual(maxOutputs);
        }),
        { numRuns: 200 }
      );
    });

    it('disabled spec always returns empty array regardless of config', () => {
      fc.assert(
        fc.property(maxOutputsArb, caseArrayArb, (maxOutputs, cases) => {
          const spec: DynamicOutputSpec = {
            enabled: false,
            mode: 'field_driven',
            sourceField: 'cases',
            outputTemplate: {
              namePrefix: 'case_',
              nameFrom: 'value',
              types: ['any'],
              labelFrom: 'label',
            },
            minOutputs: 0,
            maxOutputs,
            staticOutputs: ['default'],
          };

          const outputs = recomputeDynamicOutputs(spec, { cases });
          expect(outputs.length).toBe(0);
        }),
        { numRuns: 100 }
      );
    });

    it('output count never exceeds maxOutputs even when source array is much larger', () => {
      fc.assert(
        fc.property(
          fc.integer({ min: 1, max: 5 }),
          fc.array(caseItemArb, { minLength: 10, maxLength: 30 }),
          (maxOutputs, cases) => {
            const spec: DynamicOutputSpec = {
              enabled: true,
              mode: 'field_driven',
              sourceField: 'cases',
              outputTemplate: {
                namePrefix: 'case_',
                nameFrom: 'value',
                types: ['any'],
                labelFrom: 'label',
              },
              minOutputs: 0,
              maxOutputs,
              staticOutputs: [],
            };

            const outputs = recomputeDynamicOutputs(spec, { cases });
            expect(outputs.length).toBeLessThanOrEqual(maxOutputs);
          }
        ),
        { numRuns: 200 }
      );
    });

    it('output count is non-negative for any numeric input including negatives', () => {
      fc.assert(
        fc.property(maxOutputsArb, fc.integer({ min: -100, max: 100 }), (maxOutputs, count) => {
          const spec: DynamicOutputSpec = {
            enabled: true,
            mode: 'count_driven',
            sourceField: 'branch_count',
            outputTemplate: {
              namePrefix: 'branch_',
              namePattern: 'branch_{index}',
              types: ['any'],
              labelPattern: 'Branch {index}',
            },
            minOutputs: 0,
            maxOutputs,
            staticOutputs: [],
          };

          const outputs = recomputeDynamicOutputs(spec, {
            branch_count: count,
          });

          expect(outputs.length).toBeGreaterThanOrEqual(0);
          expect(outputs.length).toBeLessThanOrEqual(maxOutputs);
        }),
        { numRuns: 200 }
      );
    });
  });

  // Handle Name Sanitization
  describe('Handle Name Sanitization', () => {
    /**
     * For any user-provided string, sanitizeName(value) produces a result
     * matching /^[a-z0-9_-]{0,32}$/ — lowercase alphanumeric characters,
     * underscores, and hyphens only, with a maximum length of 32 characters.
     */
    it('sanitized name matches /^[a-z0-9_-]{0,32}$/ for any input string', () => {
      fc.assert(
        fc.property(rawStringArb, (raw) => {
          const result = sanitizeName(raw);
          expect(result).toMatch(SANITIZED_PATTERN);
        }),
        { numRuns: 500 }
      );
    });

    it('sanitized name is at most 32 characters for any input', () => {
      fc.assert(
        fc.property(
          fc
            .array(
              fc.constantFrom(
                ...'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789!@#$%^&*()_-+='.split(
                  ''
                )
              ),
              { minLength: 0, maxLength: 200 }
            )
            .map((chars) => chars.join('')),
          (raw) => {
            const result = sanitizeName(raw);
            expect(result.length).toBeLessThanOrEqual(32);
          }
        ),
        { numRuns: 500 }
      );
    });

    it('sanitized name has no leading underscores or hyphens', () => {
      fc.assert(
        fc.property(rawStringArb, (raw) => {
          const result = sanitizeName(raw);
          if (result.length > 0) {
            expect(result[0]).not.toMatch(/[_-]/);
          }
        }),
        { numRuns: 500 }
      );
    });

    it('sanitized name has no trailing underscores or hyphens', () => {
      fc.assert(
        fc.property(rawStringArb, (raw) => {
          const result = sanitizeName(raw);
          if (result.length > 0) {
            expect(result[result.length - 1]).not.toMatch(/[_-]/);
          }
        }),
        { numRuns: 500 }
      );
    });

    it('sanitized name contains only lowercase characters (no uppercase)', () => {
      fc.assert(
        fc.property(
          fc
            .array(
              fc.constantFrom(
                ...'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-!@#'.split('')
              ),
              { minLength: 1, maxLength: 64 }
            )
            .map((chars) => chars.join('')),
          (raw) => {
            const result = sanitizeName(raw);
            expect(result).toBe(result.toLowerCase());
          }
        ),
        { numRuns: 300 }
      );
    });

    it('sanitized name is stable (idempotent after first sanitization)', () => {
      fc.assert(
        fc.property(rawStringArb, (raw) => {
          const once = sanitizeName(raw);
          const twice = sanitizeName(once);
          expect(twice).toBe(once);
        }),
        { numRuns: 300 }
      );
    });
  });
});
