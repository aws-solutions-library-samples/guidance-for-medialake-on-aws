import { describe, expect, it } from 'vitest';
import {
  defaultObject,
  fieldKind,
  pointerToPath,
  pruneEmpty,
  validateSchemaValue,
  withDefaults,
  type JsonSchema,
} from '../model';

const t = (key: string, params?: Record<string, unknown>) =>
  params ? `${key}:${Object.values(params).join(',')}` : key;

const schema: JsonSchema = {
  type: 'object',
  required: ['title'],
  properties: {
    title: { type: 'string', minLength: 2, maxLength: 5 },
    code: { type: 'string', pattern: '^[A-Z]+$' },
    year: { type: 'integer', minimum: 1900, maximum: 2100 },
    ratio: { type: 'number' },
    kind: { enum: ['a', 'b'], default: 'a' },
    tags: { type: 'array', items: { type: 'string' }, maxItems: 2 },
    address: {
      type: 'object',
      required: ['city'],
      properties: { city: { type: 'string' } },
    },
  },
};

describe('fieldKind', () => {
  it('reads enums, unions and implied objects', () => {
    expect(fieldKind({ enum: [1, 2] })).toBe('enum');
    expect(fieldKind({ type: ['string', 'null'] })).toBe('string');
    expect(fieldKind({ properties: {} })).toBe('object');
    expect(fieldKind({ oneOf: [] })).toBeUndefined();
  });
});

describe('defaults', () => {
  it('applies schema defaults and keeps stored values', () => {
    expect(defaultObject(schema)).toEqual({ kind: 'a', tags: [], address: {} });
    expect(withDefaults(schema, { title: 'Hi', kind: 'b' })).toMatchObject({
      title: 'Hi',
      kind: 'b',
    });
  });
});

describe('validateSchemaValue', () => {
  it('reports required, length, pattern, range, integer and array limits by path', () => {
    const errors = validateSchemaValue(
      schema,
      { title: 'x', code: 'ab', year: 1800, tags: ['a', 'b', 'c'], address: {} },
      t
    );
    expect(Object.keys(errors).sort()).toEqual(
      ['address.city', 'code', 'tags', 'title', 'year'].sort()
    );
    expect(errors.title).toContain('MIN_LENGTH');
    expect(errors.year).toContain('MINIMUM');
    expect(errors.tags).toContain('MAX_ITEMS');
  });

  it('flags a missing required field and non-integers, and passes a good value', () => {
    expect(validateSchemaValue(schema, {}, t).title).toContain('REQUIRED');
    expect(
      validateSchemaValue(schema, { title: 'ok', year: 2000.5, address: { city: 'x' } }, t)
    ).toHaveProperty('year');
    expect(
      validateSchemaValue(schema, { title: 'ok', year: 2000, address: { city: 'x' } }, t)
    ).toEqual({});
  });

  it('checks each primitive array entry', () => {
    const errors = validateSchemaValue(
      {
        type: 'object',
        properties: { tags: { type: 'array', items: { type: 'string', minLength: 3 } } },
      },
      { tags: ['abc', 'a', ''] },
      t
    );
    expect(Object.keys(errors).sort()).toEqual(['tags[1]', 'tags[2]']);
  });
});

describe('paths and pruning', () => {
  it('converts the API error pointer to a form path', () => {
    expect(pointerToPath('address/city')).toBe('address.city');
    expect(pointerToPath('tags/1')).toBe('tags[1]');
    expect(pointerToPath('')).toBe('');
  });

  it('drops empty values, recursively', () => {
    expect(pruneEmpty({ a: '', b: 'x', c: { d: undefined, e: 1 } })).toEqual({
      b: 'x',
      c: { e: 1 },
    });
  });
});
