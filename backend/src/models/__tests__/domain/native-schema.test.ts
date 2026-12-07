/**
 * Unit tests for domain/native-schema.ts — the schema a native enforcement mode
 * sends to the provider's constrained decoder.
 */

import { describe, it, expect } from 'vitest';
import { toNativeWireSchema } from '../../domain/native-schema.js';

describe('toNativeWireSchema', () => {
    it('rewrites a nullable type array into the equivalent anyOf', () => {
        expect(toNativeWireSchema({ type: ['string', 'null'] })).toEqual({
            anyOf: [{ type: 'string' }, { type: 'null' }],
        });
    });

    it('keeps annotations on the outer schema and constraints on their own branch', () => {
        expect(
            toNativeWireSchema({ type: ['string', 'null'], description: 'Where they live', maxLength: 80 }),
        ).toEqual({
            description: 'Where they live',
            anyOf: [{ type: 'string', maxLength: 80 }, { type: 'null' }],
        });
    });

    it('splits an enum by type, so no branch carries a value of another type', () => {
        expect(toNativeWireSchema({ type: ['string', 'null'], enum: ['a', 'b', null] })).toEqual({
            anyOf: [{ type: 'string', enum: ['a', 'b'] }, { type: 'null' }],
        });
    });

    it('drops a branch the enum leaves empty', () => {
        expect(toNativeWireSchema({ type: ['string', 'integer'], enum: ['a'] })).toEqual({
            type: 'string',
            enum: ['a'],
        });
    });

    it('keeps an object branch with its properties', () => {
        const node = {
            type: ['object', 'null'],
            properties: { name: { type: ['string', 'null'] } },
            required: ['name'],
            additionalProperties: false,
        };
        expect(toNativeWireSchema(node)).toEqual({
            anyOf: [
                {
                    type: 'object',
                    properties: { name: { anyOf: [{ type: 'string' }, { type: 'null' }] } },
                    required: ['name'],
                    additionalProperties: false,
                },
                { type: 'null' },
            ],
        });
    });

    it('reaches nested items, $defs and combinator branches', () => {
        const out = toNativeWireSchema({
            type: 'object',
            properties: { list: { type: 'array', items: { $ref: '#/$defs/Item' } } },
            $defs: { Item: { type: ['integer', 'null'] } },
            allOf: [{ properties: { x: { type: ['boolean', 'null'] } } }],
        });
        expect(out.$defs).toEqual({ Item: { anyOf: [{ type: 'integer' }, { type: 'null' }] } });
        expect(out.allOf).toEqual([{ properties: { x: { anyOf: [{ type: 'boolean' }, { type: 'null' }] } } }]);
        expect(out.properties).toEqual({ list: { type: 'array', items: { $ref: '#/$defs/Item' } } });
    });

    it('collapses a one-element type array to the plain type', () => {
        expect(toNativeWireSchema({ type: ['string'] })).toEqual({ type: 'string' });
    });

    it('does not treat a property NAMED type as a keyword, nor touch enum data', () => {
        const schema = {
            type: 'object',
            properties: { type: { type: 'string' } },
            enum: [{ type: ['a', 'b'] }],
        };
        expect(toNativeWireSchema(schema)).toEqual(schema);
    });

    it('leaves a type array that already sits next to anyOf as written', () => {
        const schema = { type: ['string', 'null'], anyOf: [{ minLength: 1 }, { type: 'null' }] };
        expect(toNativeWireSchema(schema)).toEqual(schema);
    });

    it('does not mutate its input', () => {
        const schema = { type: 'object', properties: { a: { type: ['string', 'null'] } } };
        const before = JSON.stringify(schema);
        toNativeWireSchema(schema);
        expect(JSON.stringify(schema)).toBe(before);
    });
});
