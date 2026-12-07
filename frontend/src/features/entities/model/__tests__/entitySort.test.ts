/**
 * The grid's sort selection as the server's `sort` parameter (`entitySort.ts`).
 */

import { describe, expect, it } from 'vitest';
import { entitySortParam, fieldSortKey, fieldSortName, isFieldSort } from '../entitySort';

describe('entitySortParam', () => {
  it.each([
    [{ field: 'name', direction: 'asc' }, 'name'],
    [{ field: 'updatedAt', direction: 'desc' }, '-updatedAt'],
    [{ field: 'createdAt', direction: 'asc' }, 'createdAt'],
    [{ field: 'field:country', direction: 'asc' }, 'field.country'],
    [{ field: 'field:population', direction: 'desc' }, '-field.population'],
  ] as const)('%j → %s', (sort, expected) => {
    expect(entitySortParam(sort)).toBe(expected);
  });
});

describe('field sort keys', () => {
  it('round-trips a field name', () => {
    const key = fieldSortKey('locationType');
    expect(key).toBe('field:locationType');
    expect(isFieldSort(key)).toBe(true);
    expect(fieldSortName(key)).toBe('locationType');
  });

  it('built-in keys are not field sorts', () => {
    expect(isFieldSort('name')).toBe(false);
    expect(isFieldSort('updatedAt')).toBe(false);
  });
});

describe('lifecycleStateParam', () => {
  it('omits the default, says all for none, joins the rest sorted', async () => {
    const { lifecycleStateParam } = await import('../entitySort');
    const { DEFAULT_VISIBLE_LIFECYCLE_STATES } = await import('../../types');
    expect(lifecycleStateParam(DEFAULT_VISIBLE_LIFECYCLE_STATES)).toBeUndefined();
    expect(lifecycleStateParam([])).toBe('all');
    expect(lifecycleStateParam(['merged', 'draft'])).toBe('draft,merged');
  });
});
