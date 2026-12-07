/**
 * Node Alias Property Tests
 *
 * Property-based tests for node alias uniqueness and reference refactoring.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { generateAlias, ensureUniqueAlias } from '../services/pipelineSerializer';
import { rewriteReferences } from '../utils/reAlias';

// Generators

const titleArb = fc.string({ minLength: 1, maxLength: 64 }).filter((s) => /[a-zA-Z0-9]/.test(s));

const aliasArb = fc
  .string({ minLength: 1, maxLength: 20 })
  .filter((s) => /^[a-z][a-z0-9_]*$/.test(s));

// Property Tests

describe('Node Alias Property Tests', () => {
  /**
   * **Node Alias Uniqueness and Auto-Refactoring**
   *
   * No two nodes share the same alias; all references updated on rename.
   */
  describe('Node alias uniqueness', () => {
    it('ensureUniqueAlias never produces duplicates', () => {
      fc.assert(
        fc.property(
          aliasArb,
          fc.array(aliasArb, { minLength: 0, maxLength: 20 }),
          (baseAlias, existingAliases) => {
            const result = ensureUniqueAlias(baseAlias, existingAliases);

            // Result must not be in existing aliases (unless it equals baseAlias and baseAlias wasn't in the list)
            if (existingAliases.includes(baseAlias)) {
              expect(existingAliases).not.toContain(result);
            }

            // Result must start with the base alias
            expect(result.startsWith(baseAlias)).toBe(true);
          }
        ),
        { numRuns: 200 }
      );
    });

    it('generating aliases for multiple titles produces all unique aliases', () => {
      fc.assert(
        fc.property(fc.array(titleArb, { minLength: 2, maxLength: 15 }), (titles) => {
          const aliases: string[] = [];
          for (const title of titles) {
            const base = generateAlias(title);
            const unique = ensureUniqueAlias(base, aliases);
            aliases.push(unique);
          }

          // All aliases must be unique
          const uniqueSet = new Set(aliases);
          expect(uniqueSet.size).toBe(aliases.length);
        }),
        { numRuns: 100 }
      );
    });

    it('rewriteReferences updates every {{nodes.oldAlias.*}} reference and no other', () => {
      fc.assert(
        fc.property(
          aliasArb,
          aliasArb.filter((a) => a.length > 1),
          (oldAlias, newAlias) => {
            fc.pre(oldAlias !== newAlias);
            const values = {
              input: `{{nodes.${oldAlias}.output}}`,
              nested: { ref: `use {{nodes.${oldAlias}.data}}` },
              other: `{{nodes.${oldAlias}_x.output}}`,
            };
            const result = rewriteReferences(values, new Map([[oldAlias, newAlias]]));
            const serialized = JSON.stringify(result);
            expect(serialized).not.toContain(`{{nodes.${oldAlias}.`);
            expect(result.input).toBe(`{{nodes.${newAlias}.output}}`);
            expect(result.nested.ref).toBe(`use {{nodes.${newAlias}.data}}`);
            // A longer alias that starts with the old one is a different step.
            expect(result.other).toBe(`{{nodes.${oldAlias}_x.output}}`);
          }
        ),
        { numRuns: 100 }
      );
    });
  });
});
