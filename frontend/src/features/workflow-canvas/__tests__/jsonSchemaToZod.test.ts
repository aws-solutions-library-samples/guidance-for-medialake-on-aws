import { describe, it, expect } from 'vitest';
import { jsonSchemaToZod } from '../utils/jsonSchemaToZod';
import type { JSONSchema7 } from '../utils/jsonSchemaToZod';

describe('jsonSchemaToZod', () => {
  describe('type: object', () => {
    it('converts object with required and optional fields', () => {
      const schema: JSONSchema7 = {
        type: 'object',
        properties: {
          name: { type: 'string' },
          age: { type: 'number' },
        },
        required: ['name'],
      };
      const zod = jsonSchemaToZod(schema);

      expect(zod.safeParse({ name: 'Alice', age: 30 }).success).toBe(true);
      expect(zod.safeParse({ name: 'Alice' }).success).toBe(true);
      expect(zod.safeParse({}).success).toBe(false);
    });

    it('handles nested objects recursively', () => {
      const schema: JSONSchema7 = {
        type: 'object',
        properties: {
          config: {
            type: 'object',
            properties: {
              enabled: { type: 'boolean' },
            },
            required: ['enabled'],
          },
        },
        required: ['config'],
      };
      const zod = jsonSchemaToZod(schema);

      expect(zod.safeParse({ config: { enabled: true } }).success).toBe(true);
      expect(zod.safeParse({ config: {} }).success).toBe(false);
      expect(zod.safeParse({}).success).toBe(false);
    });

    it('handles object with no properties', () => {
      const schema: JSONSchema7 = { type: 'object' };
      const zod = jsonSchemaToZod(schema);
      expect(zod.safeParse({}).success).toBe(true);
    });
  });

  describe('type: string', () => {
    it('converts basic string', () => {
      const zod = jsonSchemaToZod({ type: 'string' });
      expect(zod.safeParse('hello').success).toBe(true);
      expect(zod.safeParse(123).success).toBe(false);
    });

    it('applies minLength constraint', () => {
      const zod = jsonSchemaToZod({ type: 'string', minLength: 3 });
      expect(zod.safeParse('ab').success).toBe(false);
      expect(zod.safeParse('abc').success).toBe(true);
    });

    it('applies maxLength constraint', () => {
      const zod = jsonSchemaToZod({ type: 'string', maxLength: 5 });
      expect(zod.safeParse('abcdef').success).toBe(false);
      expect(zod.safeParse('abcde').success).toBe(true);
    });

    it('applies pattern constraint', () => {
      const zod = jsonSchemaToZod({ type: 'string', pattern: '^[a-z]+$' });
      expect(zod.safeParse('abc').success).toBe(true);
      expect(zod.safeParse('ABC').success).toBe(false);
    });

    it('converts enum to z.enum', () => {
      const zod = jsonSchemaToZod({ type: 'string', enum: ['red', 'green', 'blue'] });
      expect(zod.safeParse('red').success).toBe(true);
      expect(zod.safeParse('yellow').success).toBe(false);
    });
  });

  describe('type: number', () => {
    it('converts basic number', () => {
      const zod = jsonSchemaToZod({ type: 'number' });
      expect(zod.safeParse(3.14).success).toBe(true);
      expect(zod.safeParse('nope').success).toBe(false);
    });

    it('applies minimum constraint', () => {
      const zod = jsonSchemaToZod({ type: 'number', minimum: 0 });
      expect(zod.safeParse(-1).success).toBe(false);
      expect(zod.safeParse(0).success).toBe(true);
    });

    it('applies maximum constraint', () => {
      const zod = jsonSchemaToZod({ type: 'number', maximum: 100 });
      expect(zod.safeParse(101).success).toBe(false);
      expect(zod.safeParse(100).success).toBe(true);
    });
  });

  describe('type: integer', () => {
    it('rejects non-integer numbers', () => {
      const zod = jsonSchemaToZod({ type: 'integer' });
      expect(zod.safeParse(5).success).toBe(true);
      expect(zod.safeParse(5.5).success).toBe(false);
    });

    it('applies min/max constraints', () => {
      const zod = jsonSchemaToZod({ type: 'integer', minimum: 1, maximum: 10 });
      expect(zod.safeParse(0).success).toBe(false);
      expect(zod.safeParse(5).success).toBe(true);
      expect(zod.safeParse(11).success).toBe(false);
    });
  });

  describe('type: boolean', () => {
    it('converts boolean', () => {
      const zod = jsonSchemaToZod({ type: 'boolean' });
      expect(zod.safeParse(true).success).toBe(true);
      expect(zod.safeParse(false).success).toBe(true);
      expect(zod.safeParse('true').success).toBe(false);
    });
  });

  describe('type: array', () => {
    it('converts array with items schema', () => {
      const schema: JSONSchema7 = {
        type: 'array',
        items: { type: 'string' },
      };
      const zod = jsonSchemaToZod(schema);
      expect(zod.safeParse(['a', 'b']).success).toBe(true);
      expect(zod.safeParse([1, 2]).success).toBe(false);
    });

    it('applies maxItems constraint', () => {
      const schema: JSONSchema7 = {
        type: 'array',
        items: { type: 'number' },
        maxItems: 2,
      };
      const zod = jsonSchemaToZod(schema);
      expect(zod.safeParse([1, 2]).success).toBe(true);
      expect(zod.safeParse([1, 2, 3]).success).toBe(false);
    });

    it('falls back to z.any() items when no items schema', () => {
      const zod = jsonSchemaToZod({ type: 'array' });
      expect(zod.safeParse([1, 'two', true]).success).toBe(true);
    });
  });

  describe('unrecognized type', () => {
    it('falls back to z.any()', () => {
      const zod = jsonSchemaToZod({ type: 'null' } as JSONSchema7);
      expect(zod.safeParse(null).success).toBe(true);
      expect(zod.safeParse('anything').success).toBe(true);
    });

    it('handles missing type', () => {
      const zod = jsonSchemaToZod({});
      expect(zod.safeParse('anything').success).toBe(true);
    });
  });

  describe('complex nested schema', () => {
    it('handles a realistic node configSchema', () => {
      const schema: JSONSchema7 = {
        type: 'object',
        properties: {
          recipients: {
            type: 'array',
            items: { type: 'string', pattern: '^[^@]+@[^@]+$' },
            maxItems: 50,
          },
          subject: { type: 'string', minLength: 1, maxLength: 200 },
          priority: { type: 'string', enum: ['low', 'normal', 'high'] },
          retries: { type: 'integer', minimum: 0, maximum: 5 },
          enabled: { type: 'boolean' },
        },
        required: ['recipients', 'subject'],
      };
      const zod = jsonSchemaToZod(schema);

      const valid = {
        recipients: ['user@example.com'],
        subject: 'Test',
        priority: 'high',
        retries: 3,
        enabled: true,
      };
      expect(zod.safeParse(valid).success).toBe(true);

      // Missing required field
      expect(zod.safeParse({ recipients: ['a@b.com'] }).success).toBe(false);

      // Invalid enum
      expect(
        zod.safeParse({ recipients: ['a@b.com'], subject: 'Hi', priority: 'urgent' }).success
      ).toBe(false);

      // Integer out of range
      expect(zod.safeParse({ recipients: ['a@b.com'], subject: 'Hi', retries: 10 }).success).toBe(
        false
      );
    });
  });
});
