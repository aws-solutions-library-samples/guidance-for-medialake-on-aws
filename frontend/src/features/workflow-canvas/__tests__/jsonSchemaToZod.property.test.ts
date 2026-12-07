/**
 * JSON Schema to Zod Equivalence Property Tests
 *
 * Property-based tests using fast-check to verify that jsonSchemaToZod
 * produces Zod schemas that behave equivalently to JSON Schema validation.
 *
 * Since we can't call the Python backend from frontend tests, we test
 * equivalence by generating random JSON Schemas and configs, then verifying:
 * 1. Configs matching the schema → safeParse succeeds
 * 2. Configs violating the schema → safeParse fails
 *
 * This proves the Zod schema behaves equivalently to JSON Schema validation.
 *
 * JSON Schema to Zod equivalence
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { jsonSchemaToZod } from '../utils/jsonSchemaToZod';
import type { JSONSchema7 } from '../utils/jsonSchemaToZod';

/** Primitive property types supported by jsonSchemaToZod */
type PrimitiveType = 'string' | 'number' | 'integer' | 'boolean';

/** Generate a random primitive JSON Schema property */
function primitiveSchemaArb(): fc.Arbitrary<{ schema: JSONSchema7; type: PrimitiveType }> {
  return fc.oneof(
    fc.record({
      schema: fc.constant({ type: 'string' } as JSONSchema7),
      type: fc.constant('string' as PrimitiveType),
    }),
    fc.record({
      schema: fc.constant({ type: 'number' } as JSONSchema7),
      type: fc.constant('number' as PrimitiveType),
    }),
    fc.record({
      schema: fc.constant({ type: 'integer' } as JSONSchema7),
      type: fc.constant('integer' as PrimitiveType),
    }),
    fc.record({
      schema: fc.constant({ type: 'boolean' } as JSONSchema7),
      type: fc.constant('boolean' as PrimitiveType),
    })
  );
}

/** Generate a value that matches a given primitive type */
function validValueForType(type: PrimitiveType): fc.Arbitrary<unknown> {
  switch (type) {
    case 'string':
      return fc.string({ minLength: 0, maxLength: 50 });
    case 'number':
      return fc.double({ min: -1000, max: 1000, noNaN: true, noDefaultInfinity: true });
    case 'integer':
      return fc.integer({ min: -1000, max: 1000 });
    case 'boolean':
      return fc.boolean();
  }
}

/**
 * Generate a random object JSON Schema with 1-5 properties,
 * a subset marked as required, and a matching valid config.
 */
function objectSchemaWithValidConfig(): fc.Arbitrary<{
  schema: JSONSchema7;
  config: Record<string, unknown>;
}> {
  return fc
    .array(fc.tuple(fc.stringMatching(/^[a-z][a-zA-Z0-9]{0,9}$/), primitiveSchemaArb()), {
      minLength: 1,
      maxLength: 5,
    })
    .chain((entries) => {
      // Deduplicate property names
      const uniqueEntries = new Map<string, { schema: JSONSchema7; type: PrimitiveType }>();
      for (const [name, schemaInfo] of entries) {
        if (!uniqueEntries.has(name)) {
          uniqueEntries.set(name, schemaInfo);
        }
      }
      const propEntries = [...uniqueEntries.entries()];

      // Pick a random subset of keys as required
      return fc
        .subarray(
          propEntries.map(([k]) => k),
          { minLength: 0 }
        )
        .chain((requiredKeys) => {
          // Generate valid values for all properties
          const valueArbs: Record<string, fc.Arbitrary<unknown>> = {};
          for (const [name, info] of propEntries) {
            valueArbs[name] = validValueForType(info.type);
          }

          return fc.record(valueArbs).map((values) => {
            const properties: Record<string, JSONSchema7> = {};
            for (const [name, info] of propEntries) {
              properties[name] = info.schema;
            }

            const schema: JSONSchema7 = {
              type: 'object',
              properties,
              required: requiredKeys,
            };

            return { schema, config: values };
          });
        });
    });
}

/**
 * Generate a random object JSON Schema and a config that is missing
 * at least one required field.
 */
function objectSchemaWithMissingRequired(): fc.Arbitrary<{
  schema: JSONSchema7;
  config: Record<string, unknown>;
}> {
  return fc
    .array(fc.tuple(fc.stringMatching(/^[a-z][a-zA-Z0-9]{0,9}$/), primitiveSchemaArb()), {
      minLength: 2,
      maxLength: 5,
    })
    .chain((entries) => {
      const uniqueEntries = new Map<string, { schema: JSONSchema7; type: PrimitiveType }>();
      for (const [name, schemaInfo] of entries) {
        if (!uniqueEntries.has(name)) {
          uniqueEntries.set(name, schemaInfo);
        }
      }
      const propEntries = [...uniqueEntries.entries()];
      if (propEntries.length < 2) {
        // Need at least 2 properties to have required + missing
        return fc.constant({
          schema: {
            type: 'object',
            properties: { a: { type: 'string' }, b: { type: 'number' } },
            required: ['a', 'b'],
          } as JSONSchema7,
          config: {} as Record<string, unknown>,
        });
      }

      const allKeys = propEntries.map(([k]) => k);

      // All keys are required
      const requiredKeys = allKeys;

      // Generate values for only a subset (omitting at least one required key)
      return fc
        .subarray(allKeys, { minLength: 0, maxLength: allKeys.length - 1 })
        .chain((includedKeys) => {
          const valueArbs: Record<string, fc.Arbitrary<unknown>> = {};
          for (const key of includedKeys) {
            const info = uniqueEntries.get(key)!;
            valueArbs[key] = validValueForType(info.type);
          }

          const valuesArb =
            Object.keys(valueArbs).length > 0 ? fc.record(valueArbs) : fc.constant({});

          return valuesArb.map((values) => {
            const properties: Record<string, JSONSchema7> = {};
            for (const [name, info] of propEntries) {
              properties[name] = info.schema;
            }

            const schema: JSONSchema7 = {
              type: 'object',
              properties,
              required: requiredKeys,
            };

            return { schema, config: values as Record<string, unknown> };
          });
        });
    });
}

describe('JSON Schema to Zod equivalence', () => {
  /**
   * JSON Schema to Zod equivalence
   */

  it('valid configs matching the schema always pass safeParse', () => {
    fc.assert(
      fc.property(objectSchemaWithValidConfig(), ({ schema, config }) => {
        const zodSchema = jsonSchemaToZod(schema);
        const result = zodSchema.safeParse(config);
        expect(result.success).toBe(true);
      }),
      { numRuns: 200 }
    );
  });

  it('configs missing required fields always fail safeParse', () => {
    fc.assert(
      fc.property(objectSchemaWithMissingRequired(), ({ schema, config }) => {
        const zodSchema = jsonSchemaToZod(schema);
        const result = zodSchema.safeParse(config);
        expect(result.success).toBe(false);
      }),
      { numRuns: 200 }
    );
  });

  it('configs with wrong types always fail safeParse', () => {
    fc.assert(
      fc.property(
        fc.oneof(
          fc.constant('string' as PrimitiveType),
          fc.constant('number' as PrimitiveType),
          fc.constant('integer' as PrimitiveType),
          fc.constant('boolean' as PrimitiveType)
        ),
        fc.stringMatching(/^[a-z][a-zA-Z0-9]{0,5}$/),
        (propType, fieldName) => {
          const schema: JSONSchema7 = {
            type: 'object',
            properties: { [fieldName]: { type: propType } },
            required: [fieldName],
          };

          const zodSchema = jsonSchemaToZod(schema);

          // Generate a value of the wrong type
          const wrongValue = (() => {
            switch (propType) {
              case 'string':
                return 42;
              case 'number':
                return 'not-a-number';
              case 'integer':
                return 'not-an-integer';
              case 'boolean':
                return 'not-a-boolean';
            }
          })();

          const result = zodSchema.safeParse({ [fieldName]: wrongValue });
          expect(result.success).toBe(false);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('number min/max constraints are enforced equivalently', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: -100, max: 100 }),
        fc.integer({ min: -100, max: 100 }),
        fc.double({ min: -200, max: 200, noNaN: true, noDefaultInfinity: true }),
        (min, max, value) => {
          // Ensure min <= max
          const lo = Math.min(min, max);
          const hi = Math.max(min, max);

          const schema: JSONSchema7 = { type: 'number', minimum: lo, maximum: hi };
          const zodSchema = jsonSchemaToZod(schema);
          const result = zodSchema.safeParse(value);

          const expectedValid = value >= lo && value <= hi;
          expect(result.success).toBe(expectedValid);
        }
      ),
      { numRuns: 200 }
    );
  });

  it('integer type rejects non-integer numbers', () => {
    fc.assert(
      fc.property(
        fc.double({ min: -1000, max: 1000, noNaN: true, noDefaultInfinity: true }),
        (value) => {
          const schema: JSONSchema7 = { type: 'integer' };
          const zodSchema = jsonSchemaToZod(schema);
          const result = zodSchema.safeParse(value);

          const expectedValid = Number.isInteger(value);
          expect(result.success).toBe(expectedValid);
        }
      ),
      { numRuns: 200 }
    );
  });

  it('string minLength/maxLength constraints are enforced equivalently', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 0, max: 20 }),
        fc.integer({ min: 0, max: 50 }),
        fc.string({ minLength: 0, maxLength: 60 }),
        (minLen, maxLen, value) => {
          const lo = Math.min(minLen, maxLen);
          const hi = Math.max(minLen, maxLen);

          const schema: JSONSchema7 = { type: 'string', minLength: lo, maxLength: hi };
          const zodSchema = jsonSchemaToZod(schema);
          const result = zodSchema.safeParse(value);

          const expectedValid = value.length >= lo && value.length <= hi;
          expect(result.success).toBe(expectedValid);
        }
      ),
      { numRuns: 200 }
    );
  });

  it('string enum constraints accept only listed values', () => {
    fc.assert(
      fc.property(
        fc.uniqueArray(fc.stringMatching(/^[a-z]{1,10}$/), { minLength: 1, maxLength: 5 }),
        fc.string({ minLength: 1, maxLength: 15 }),
        (enumValues, testValue) => {
          const schema: JSONSchema7 = { type: 'string', enum: enumValues };
          const zodSchema = jsonSchemaToZod(schema);
          const result = zodSchema.safeParse(testValue);

          const expectedValid = enumValues.includes(testValue);
          expect(result.success).toBe(expectedValid);
        }
      ),
      { numRuns: 200 }
    );
  });

  it('array with items schema validates element types', () => {
    fc.assert(
      fc.property(
        fc.oneof(
          fc.constant('string' as PrimitiveType),
          fc.constant('number' as PrimitiveType),
          fc.constant('boolean' as PrimitiveType)
        ),
        (itemType) => {
          const schema: JSONSchema7 = {
            type: 'array',
            items: { type: itemType },
          };
          const zodSchema = jsonSchemaToZod(schema);

          // Valid array with correct item types
          const validItems = (() => {
            switch (itemType) {
              case 'string':
                return ['a', 'b', 'c'];
              case 'number':
                return [1, 2.5, 3];
              case 'boolean':
                return [true, false];
            }
          })();
          expect(zodSchema.safeParse(validItems).success).toBe(true);

          // Invalid array with wrong item types
          const invalidItems = (() => {
            switch (itemType) {
              case 'string':
                return [1, 2, 3];
              case 'number':
                return ['a', 'b'];
              case 'boolean':
                return ['yes', 'no'];
            }
          })();
          expect(zodSchema.safeParse(invalidItems).success).toBe(false);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('array maxItems constraint is enforced', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 0, max: 10 }),
        fc.array(fc.string(), { minLength: 0, maxLength: 15 }),
        (maxItems, items) => {
          const schema: JSONSchema7 = {
            type: 'array',
            items: { type: 'string' },
            maxItems,
          };
          const zodSchema = jsonSchemaToZod(schema);
          const result = zodSchema.safeParse(items);

          const expectedValid = items.length <= maxItems;
          expect(result.success).toBe(expectedValid);
        }
      ),
      { numRuns: 200 }
    );
  });

  it('boolean type accepts only true/false', () => {
    fc.assert(
      fc.property(
        fc.oneof(
          fc.boolean(),
          fc.string(),
          fc.integer(),
          fc.constant(null),
          fc.constant(undefined)
        ),
        (value) => {
          const schema: JSONSchema7 = { type: 'boolean' };
          const zodSchema = jsonSchemaToZod(schema);
          const result = zodSchema.safeParse(value);

          const expectedValid = typeof value === 'boolean';
          expect(result.success).toBe(expectedValid);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('unrecognized types fall back to z.any() and accept everything', () => {
    fc.assert(
      fc.property(
        fc.oneof(fc.string(), fc.integer(), fc.boolean(), fc.constant(null), fc.constant([])),
        (value) => {
          const schema: JSONSchema7 = {};
          const zodSchema = jsonSchemaToZod(schema);
          const result = zodSchema.safeParse(value);
          expect(result.success).toBe(true);
        }
      ),
      { numRuns: 100 }
    );
  });
});
