/**
 * Unit tests for domain/schema-validator.ts.
 *
 * Hand-rolled because no `ajv` is installed. The interesting property is that it
 * REPORTS what it cannot check rather than passing it silently — a validator that
 * quietly approves everything it does not understand is worse than none.
 *
 */

import { describe, it, expect } from 'vitest';
import {
    extractJson,
    schemaIsCheckableIgnoringLeafAssertions,
    schemaIsValidatable,
    validateAgainstSchema,
} from '../../domain/schema-validator.js';

// ── Helpers ───────────────────────────────────────────────────────────

/** The violations from a validation, for terser assertions. */
function violationsOf(value: unknown, schema: Record<string, unknown>) {
    return validateAgainstSchema(value, schema).violations;
}

/** Whether a value validates cleanly. */
function isValid(value: unknown, schema: Record<string, unknown>) {
    return validateAgainstSchema(value, schema).valid;
}

// ── schemaIsValidatable ───────────────────────────────────────────────

describe('schemaIsValidatable', () => {
    it('accepts the supported subset', () => {
        const result = schemaIsValidatable({
            type: 'object',
            properties: {
                name: { type: 'string', minLength: 1 },
                tags: { type: 'array', items: { type: 'string' }, maxItems: 5 },
                score: { type: 'number', minimum: 0, maximum: 1 },
                kind: { enum: ['a', 'b'] },
            },
            required: ['name'],
            additionalProperties: false,
        });
        expect(result).toEqual({ validatable: true, unsupported: [] });
    });

    it('reports composition keywords it cannot evaluate', () => {
        const result = schemaIsValidatable({
            type: 'object',
            properties: { a: { anyOf: [{ type: 'string' }, { type: 'number' }] } },
        });
        expect(result.validatable).toBe(false);
        expect(result.unsupported).toContain('anyOf');
    });

    it('reports pattern and format', () => {
        const result = schemaIsValidatable({
            type: 'object',
            properties: {
                email: { type: 'string', format: 'email' },
                code: { type: 'string', pattern: '^[A-Z]{3}$' },
            },
        });
        expect(result.validatable).toBe(false);
        expect([...result.unsupported].sort()).toEqual(['format', 'pattern']);
    });

    it('reports a remote $ref it cannot resolve', () => {
        const result = schemaIsValidatable({
            type: 'object',
            properties: { a: { $ref: 'https://example.com/other.json#/x' } },
        });
        expect(result.validatable).toBe(false);
        expect(result.unsupported.join(' ')).toContain('$ref');
    });

    it('accepts a local $ref', () => {
        const result = schemaIsValidatable({
            type: 'object',
            properties: { a: { $ref: '#/$defs/thing' } },
            $defs: { thing: { type: 'string' } },
        });
        expect(result.validatable).toBe(true);
    });

    it('bounds recursion on a self-referential schema', () => {
        // A cyclic schema must terminate rather than blow the stack.
        const schema: Record<string, unknown> = { type: 'object', properties: {} };
        (schema.properties as Record<string, unknown>).self = schema;
        expect(() => schemaIsValidatable(schema)).not.toThrow();
    });

    it('reads a property called pattern as a name, not the keyword', () => {
        // The speaker-name extraction prompt names its evidence class `pattern`;
        // reading that as the keyword made its whole schema look uncheckable.
        const result = schemaIsValidatable({
            type: 'object',
            properties: {
                pattern: { type: 'string', enum: ['self_introduction', 'attribution'] },
                format: { type: 'string' },
            },
            required: ['pattern', 'format'],
            $defs: { anyOf: { type: 'string' } },
        });
        expect(result).toEqual({ validatable: true, unsupported: [] });
    });

    it('still reports the keyword when a property of that name uses it', () => {
        const result = schemaIsValidatable({
            type: 'object',
            properties: { pattern: { type: 'string', pattern: '^[a-z_]+$' } },
        });
        expect(result.unsupported).toEqual(['pattern']);
    });

    it('does not read keywords out of instance data in enum, const, default or examples', () => {
        const result = schemaIsValidatable({
            type: 'object',
            properties: {
                a: { type: 'object', enum: [{ pattern: 'x' }], default: { anyOf: [] } },
                b: { const: { not: true }, examples: [{ format: 'mp4' }] },
            },
        });
        expect(result).toEqual({ validatable: true, unsupported: [] });
    });
});

// ── schemaIsCheckableIgnoringLeafAssertions ───────────────────────────

describe('schemaIsCheckableIgnoringLeafAssertions', () => {
    it('checks a schema whose only unsupported keywords are pattern and format, naming them', () => {
        const result = schemaIsCheckableIgnoringLeafAssertions({
            type: 'object',
            properties: {
                email: { type: 'string', format: 'email' },
                code: { type: 'string', pattern: '^[A-Z]{3}$' },
            },
            required: ['email', 'code'],
        });
        expect(result.checkable).toBe(true);
        expect([...result.skipped].sort()).toEqual(['format', 'pattern']);
    });

    it('refuses a combinator, which can change what an object may contain', () => {
        // Under `additionalProperties: false`, a property admitted only through an
        // `anyOf` branch would be reported as unexpected — a false violation.
        const result = schemaIsCheckableIgnoringLeafAssertions({
            type: 'object',
            properties: { a: { type: 'string' } },
            additionalProperties: false,
            anyOf: [{ properties: { b: { type: 'string' } } }],
        });
        expect(result.checkable).toBe(false);
    });

    it('refuses patternProperties and a remote $ref for the same reason', () => {
        expect(
            schemaIsCheckableIgnoringLeafAssertions({
                type: 'object',
                patternProperties: { '^x-': { type: 'string' } },
                additionalProperties: false,
            }).checkable,
        ).toBe(false);
        expect(
            schemaIsCheckableIgnoringLeafAssertions({
                type: 'object',
                properties: { a: { $ref: 'https://example.com/other.json#/x' } },
            }).checkable,
        ).toBe(false);
    });

    it('checks the fully supported subset with nothing skipped', () => {
        expect(
            schemaIsCheckableIgnoringLeafAssertions({
                type: 'object',
                properties: { a: { type: 'string' } },
                required: ['a'],
            }),
        ).toEqual({ checkable: true, skipped: [] });
    });
});

// ── validateAgainstSchema ─────────────────────────────────────────────

describe('validateAgainstSchema', () => {
    const schema = {
        type: 'object',
        properties: {
            title: { type: 'string', minLength: 3, maxLength: 20 },
            count: { type: 'integer', minimum: 1 },
            ratio: { type: 'number', exclusiveMaximum: 1 },
            kind: { enum: ['news', 'sport'] },
            tags: { type: 'array', items: { type: 'string' }, minItems: 1 },
        },
        required: ['title', 'count'],
        additionalProperties: false,
    };

    it('accepts a conforming object', () => {
        const result = validateAgainstSchema(
            { title: 'Hello', count: 2, ratio: 0.5, kind: 'news', tags: ['a'] },
            schema,
        );
        expect(result).toEqual({ valid: true, violations: [] });
    });

    it('reports a missing required property with its path', () => {
        const violations = violationsOf({ title: 'Hello' }, schema);
        expect(violations).toHaveLength(1);
        expect(violations[0].path).toContain('count');
    });

    it('reports a type mismatch', () => {
        const violations = violationsOf({ title: 5, count: 1 }, schema);
        expect(violations.some((v) => v.path.includes('title'))).toBe(true);
    });

    it('does not pile extra violations onto a type mismatch', () => {
        // A minLength complaint reported against a number is noise that buries
        // the one thing the model needs to fix.
        const violations = violationsOf({ title: 5, count: 1 }, schema);
        expect(violations.filter((v) => v.path.includes('title'))).toHaveLength(1);
    });

    it('accepts an integer where a number is required', () => {
        // JSON has one numeric type, so `0` arriving for a `number` field is
        // correct rather than a mismatch.
        expect(isValid({ title: 'abc', count: 1, ratio: 0 }, schema)).toBe(true);
    });

    it('rejects a float where an integer is required', () => {
        const violations = violationsOf({ title: 'abc', count: 1.5 }, schema);
        expect(violations.some((v) => v.path.includes('count'))).toBe(true);
    });

    it('enforces string length bounds', () => {
        expect(isValid({ title: 'ab', count: 1 }, schema)).toBe(false);
        expect(isValid({ title: 'x'.repeat(21), count: 1 }, schema)).toBe(false);
    });

    it('enforces numeric bounds including exclusive ones', () => {
        expect(isValid({ title: 'abc', count: 0 }, schema)).toBe(false);
        expect(isValid({ title: 'abc', count: 1, ratio: 1 }, schema)).toBe(false);
        expect(isValid({ title: 'abc', count: 1, ratio: 0.999 }, schema)).toBe(true);
    });

    it('enforces enum membership', () => {
        const violations = violationsOf({ title: 'abc', count: 1, kind: 'weather' }, schema);
        expect(violations.some((v) => v.path.includes('kind'))).toBe(true);
    });

    it('enforces array item types and minItems', () => {
        expect(isValid({ title: 'abc', count: 1, tags: [] }, schema)).toBe(false);
        const violations = violationsOf({ title: 'abc', count: 1, tags: [1] }, schema);
        // The index is in the path so the model is told which item was wrong.
        expect(violations.some((v) => v.path.includes('tags[0]'))).toBe(true);
    });

    it('rejects an unexpected property under additionalProperties: false', () => {
        const violations = violationsOf({ title: 'abc', count: 1, extra: 1 }, schema);
        expect(violations.some((v) => v.path.includes('extra'))).toBe(true);
    });

    it('allows extra properties when additionalProperties is not false', () => {
        const open = { type: 'object', properties: { a: { type: 'string' } } };
        expect(isValid({ a: 'x', b: 1 }, open)).toBe(true);
    });

    it('enforces const', () => {
        const constSchema = { type: 'object', properties: { v: { const: 42 } } };
        expect(isValid({ v: 42 }, constSchema)).toBe(true);
        expect(isValid({ v: 43 }, constSchema)).toBe(false);
    });

    it('compares enum members structurally, not by reference', () => {
        const structural = { enum: [{ a: [1, 2] }] };
        expect(isValid({ a: [1, 2] }, structural)).toBe(true);
        expect(isValid({ a: [2, 1] }, structural)).toBe(false);
    });

    it('resolves a local $ref', () => {
        const refSchema = {
            type: 'object',
            properties: { item: { $ref: '#/$defs/item' } },
            $defs: {
                item: { type: 'object', properties: { n: { type: 'integer' } }, required: ['n'] },
            },
        };
        expect(isValid({ item: { n: 1 } }, refSchema)).toBe(true);
        expect(isValid({ item: {} }, refSchema)).toBe(false);
    });

    it('reports an unresolvable $ref rather than passing it', () => {
        const broken = { type: 'object', properties: { a: { $ref: '#/$defs/missing' } } };
        const violations = violationsOf({ a: 1 }, broken);
        expect(violations[0].message).toContain('$ref');
    });

    it('honours nullable', () => {
        const nullableSchema = {
            type: 'object',
            properties: { a: { type: 'string', nullable: true } },
        };
        expect(isValid({ a: null }, nullableSchema)).toBe(true);
        const strict = { type: 'object', properties: { a: { type: 'string' } } };
        expect(isValid({ a: null }, strict)).toBe(false);
    });

    it('honours a null member in a type array', () => {
        const unionSchema = { type: 'object', properties: { a: { type: ['string', 'null'] } } };
        expect(isValid({ a: null }, unionSchema)).toBe(true);
        expect(isValid({ a: 'x' }, unionSchema)).toBe(true);
        expect(isValid({ a: 1 }, unionSchema)).toBe(false);
    });

    it('validates nested objects with a dotted path', () => {
        const nested = {
            type: 'object',
            properties: {
                outer: {
                    type: 'object',
                    properties: { inner: { type: 'integer' } },
                    required: ['inner'],
                },
            },
        };
        const violations = violationsOf({ outer: { inner: 'no' } }, nested);
        expect(violations[0].path).toBe('outer.inner');
    });

    it('reports a top-level type mismatch', () => {
        expect(isValid('a string', schema)).toBe(false);
    });

    it('treats present-but-undefined as missing', () => {
        // `JSON.parse` never produces it, but a hand-built object can.
        expect(isValid({ title: 'abc', count: undefined }, schema)).toBe(false);
    });
});

// ── extractJson ───────────────────────────────────────────────────────

describe('extractJson', () => {
    it('parses a bare JSON body', () => {
        expect(extractJson('{"a":1}')).toEqual({ a: 1 });
    });

    it('tolerates surrounding whitespace', () => {
        expect(extractJson('\n  {"a":1}\n')).toEqual({ a: 1 });
    });

    it('extracts from a fenced json block', () => {
        expect(extractJson('Here you go:\n```json\n{"a":1}\n```\nHope that helps.')).toEqual({
            a: 1,
        });
    });

    it('extracts from an unfenced block with no language tag', () => {
        expect(extractJson('```\n{"a":1}\n```')).toEqual({ a: 1 });
    });

    it('extracts an object embedded in prose', () => {
        expect(extractJson('Sure! {"a": 1, "b": "x"} — done.')).toEqual({ a: 1, b: 'x' });
    });

    it('extracts a top-level array', () => {
        expect(extractJson('Results: [1, 2, 3]')).toEqual([1, 2, 3]);
    });

    it('does not stop at a brace inside a string', () => {
        // Naive brace counting closes early on the `}` in the string value and
        // produces invalid JSON.
        expect(extractJson('prose {"a": "closing } brace", "b": 2}')).toEqual({
            a: 'closing } brace',
            b: 2,
        });
    });

    it('handles an escaped quote inside a string', () => {
        expect(extractJson('prose {"a": "say \\"hi\\"", "b": 1}')).toEqual({
            a: 'say "hi"',
            b: 1,
        });
    });

    it('handles nested objects', () => {
        expect(extractJson('text {"a": {"b": {"c": 1}}} more')).toEqual({ a: { b: { c: 1 } } });
    });

    it('throws when there is no JSON at all', () => {
        expect(() => extractJson('I am afraid I cannot do that.')).toThrow(/parseable JSON/);
    });

    it('throws on an unterminated object', () => {
        expect(() => extractJson('prose {"a": 1')).toThrow(/parseable JSON/);
    });
});
