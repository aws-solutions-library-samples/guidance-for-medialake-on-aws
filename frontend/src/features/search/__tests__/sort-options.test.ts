/**
 * sort-options — flag-driven sort allow-list tests.
 */
import { describe, it, expect } from 'vitest';
import {
  buildSortOptions,
  isSortAllowed,
  INTRINSIC_SORT_OPTIONS,
} from '../components/sort-options';

describe('buildSortOptions', () => {
  it('offers only the intrinsic sorts when no allow-list is provided', () => {
    const opts = buildSortOptions(undefined);
    expect(opts).toEqual(INTRINSIC_SORT_OPTIONS);
  });

  it('appends asc/desc pairs for each non-intrinsic sortable field', () => {
    const opts = buildSortOptions(['shoot_day']);
    const fields = opts.map((o) => o.id);
    expect(fields).toContain('shoot_day-asc');
    expect(fields).toContain('shoot_day-desc');
  });

  it('does not duplicate intrinsic fields present in the allow-list', () => {
    const opts = buildSortOptions(['updatedAt', 'shoot_day']);
    // `updatedAt` is intrinsic — not re-added as a field-driven pair.
    expect(opts.filter((o) => o.field === 'updatedAt')).toHaveLength(1);
    expect(opts.filter((o) => o.field === 'shoot_day')).toHaveLength(2);
  });

  it('does not offer a name sort the blended list cannot honour', () => {
    // A moment has no name, and the query builder honours only relevance/updatedAt/
    // createdAt intrinsically: a `name` option would degrade to relevance in silence.
    expect(buildSortOptions(undefined).some((o) => o.field === 'name')).toBe(false);
  });

  it('offers a profile-exposed title sort as a field-driven pair', () => {
    // The escape hatch: title ordering is available, but only when the PROFILE says so.
    const opts = buildSortOptions(['asset.title']);
    expect(opts.map((o) => o.id)).toContain('asset.title-asc');
  });
});

describe('isSortAllowed', () => {
  it('allows intrinsic sorts regardless of the allow-list', () => {
    expect(isSortAllowed('relevance', 'desc', undefined)).toBe(true);
    expect(isSortAllowed('updatedAt', 'desc', [])).toBe(true);
  });

  it('rejects a name sort no longer offered', () => {
    expect(isSortAllowed('name', 'asc', [])).toBe(false);
  });

  it('allows a field-driven sort only when in the allow-list', () => {
    expect(isSortAllowed('shoot_day', 'asc', ['shoot_day'])).toBe(true);
    expect(isSortAllowed('shoot_day', 'asc', [])).toBe(false);
    // Non-sortable field is not offered → not allowed.
    expect(isSortAllowed('secret_field', 'desc', ['shoot_day'])).toBe(false);
  });
});
