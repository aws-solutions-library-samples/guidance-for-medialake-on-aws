/**
 * A settings-form schema problem in words (see utils/schemaIssueMessage).
 *
 * Driven by the issues Zod really raises for the schemas jsonSchemaToZod builds, so a
 * Zod upgrade that renames an issue code or field fails here rather than putting
 * "This value is not valid." under every field.
 */

import { describe, expect, it } from 'vitest';
import { jsonSchemaToZod } from '../utils/jsonSchemaToZod';
import { schemaIssueMessage } from '../utils/schemaIssueMessage';

const SCHEMA = jsonSchemaToZod({
  type: 'object',
  properties: {
    length: { type: 'integer', minimum: 600, maximum: 86400 },
    ratio: { type: 'number', maximum: 1 },
    schedule: { type: 'string', maxLength: 12, pattern: '^\\S+( \\S+){5}$' },
    name: { type: 'string', minLength: 2 },
    mode: { type: 'string', enum: ['none', 'fixed_duration'] },
    include: { type: 'array', items: { type: 'string' }, maxItems: 1 },
    region: { type: 'string' },
  },
  required: ['region'],
});

/** The message for the one problem ``value`` has. */
function messageFor(value: Record<string, unknown>) {
  const result = SCHEMA.safeParse(value);
  if (result.success) throw new Error('expected a problem');
  expect(result.error.issues).toHaveLength(1);
  const issue = result.error.issues[0]!;
  const actual = issue.path.reduce<unknown>(
    (node, key) => (node as Record<string, unknown> | undefined)?.[String(key)],
    value
  );
  return schemaIssueMessage(issue, actual);
}

const valid = { region: 'eu-west-1' };

describe('schemaIssueMessage', () => {
  it.each([
    ['below a minimum', { length: 300 }, { key: 'FORM.VALUE_MIN', params: { limit: 600 } }],
    ['above a maximum', { length: 90000 }, { key: 'FORM.VALUE_MAX', params: { limit: 86400 } }],
    ['a fraction for a whole number', { length: 700.5 }, { key: 'FORM.VALUE_WHOLE_NUMBER' }],
    ['text for a number', { length: 'soon' }, { key: 'FORM.VALUE_NUMBER' }],
    ['above a decimal maximum', { ratio: 2 }, { key: 'FORM.VALUE_MAX', params: { limit: 1 } }],
    ['text in the wrong format', { schedule: 'every day' }, { key: 'FORM.VALUE_FORMAT' }],
    [
      'text too long',
      { schedule: 'a b c d e fgh' },
      { key: 'FORM.VALUE_TEXT_MAX', params: { count: 12 } },
    ],
    ['text too short', { name: 'a' }, { key: 'FORM.VALUE_TEXT_MIN', params: { count: 2 } }],
    ['a value not offered', { mode: 'hourly' }, { key: 'FORM.VALUE_CHOICE' }],
    [
      'too many entries',
      { include: ['a/', 'b/'] },
      { key: 'FORM.TEXT_LIST_MAX', params: { count: 1 } },
    ],
  ])('says %s', (_case, value, expected) => {
    expect(messageFor({ ...valid, ...value })).toEqual(expected);
  });

  it('reads an absent value as required, whatever type was expected', () => {
    expect(messageFor({})).toEqual({ key: 'FORM.VALUE_REQUIRED' });
  });

  it('tells an exclusive bound from an inclusive one', () => {
    expect(
      schemaIssueMessage({ code: 'too_small', origin: 'number', minimum: 0, inclusive: false }, -1)
    ).toEqual({ key: 'FORM.VALUE_MIN_EXCLUSIVE', params: { limit: 0 } });
    expect(
      schemaIssueMessage({ code: 'too_big', origin: 'number', maximum: 10, inclusive: false }, 10)
    ).toEqual({ key: 'FORM.VALUE_MAX_EXCLUSIVE', params: { limit: 10 } });
    expect(
      schemaIssueMessage({ code: 'too_small', origin: 'array', minimum: 1, inclusive: true }, [])
    ).toEqual({ key: 'FORM.TEXT_LIST_MIN', params: { count: 1 } });
  });

  it('says a step problem, and something general for anything else', () => {
    expect(schemaIssueMessage({ code: 'not_multiple_of', divisor: 5 }, 7)).toEqual({
      key: 'FORM.VALUE_MULTIPLE_OF',
      params: { limit: 5 },
    });
    expect(schemaIssueMessage({ code: 'custom' }, 'x')).toEqual({ key: 'FORM.VALUE_INVALID' });
    expect(schemaIssueMessage({ code: 'too_small', origin: 'date', minimum: 1 }, 0)).toEqual({
      key: 'FORM.VALUE_INVALID',
    });
  });
});
