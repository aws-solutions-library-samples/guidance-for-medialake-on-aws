import { describe, expect, it } from 'vitest';
import { cleanFieldFilters, fieldFilterSearch, sameFieldFilters } from '../fieldFilterUrl';

describe('fieldFilterSearch', () => {
  it('writes fields only alongside one type', () => {
    expect(fieldFilterSearch('location', { country: ['France'] })).toEqual({
      type: 'location',
      fields: { country: ['France'] },
    });
    expect(fieldFilterSearch(undefined, { country: ['France'] })).toEqual({
      type: undefined,
      fields: undefined,
    });
    expect(fieldFilterSearch('location', {})).toEqual({ type: 'location', fields: undefined });
  });
});

describe('cleanFieldFilters', () => {
  it('drops unreadable values from a hand-edited URL', () => {
    expect(cleanFieldFilters('x')).toEqual({});
    expect(cleanFieldFilters(['a'])).toEqual({});
    expect(
      cleanFieldFilters({ country: 'France', city: [1, '', 'Lyon', 'Lyon'], ' ': ['x'] })
    ).toEqual({
      city: ['Lyon'],
    });
  });

  it('compares selections regardless of order', () => {
    expect(sameFieldFilters({ b: ['2', '1'], a: ['x'] }, { a: ['x'], b: ['1', '2'] })).toBe(true);
    expect(sameFieldFilters({ a: ['x'] }, {})).toBe(false);
  });
});
