/**
 * The entities list's default sort matches what the API returns, and selections that
 * belong to one entity type (its field filters, a sort on one of its fields) are dropped
 * when the type selection changes.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook, act } from '@testing-library/react';

type StoreModule = typeof import('../entitiesStore');
let store: StoreModule;

beforeEach(async () => {
  vi.resetModules();
  store = await import('../entitiesStore');
});

function useStore() {
  return renderHook(() => ({
    sort: store.useEntitySort(),
    filters: store.useEntityFilters(),
    actions: store.useEntitiesActions(),
  })).result;
}

describe('entities store — sort', () => {
  it('starts on newest update first, which is the API default', () => {
    const sort = renderHook(() => store.useEntitySort()).result.current;
    expect(sort).toEqual({ field: 'updatedAt', direction: 'desc' });
  });

  it('can be changed to name order', () => {
    const result = useStore();
    act(() => result.current.actions.setSort({ field: 'name', direction: 'asc' }));
    expect(result.current.sort).toEqual({ field: 'name', direction: 'asc' });
  });
});

describe('entities store — type-scoped selections', () => {
  it('a type change clears field filters and a field sort', () => {
    const result = useStore();
    act(() => {
      result.current.actions.setFilters({ entityTypes: ['location'] });
      result.current.actions.setFilters({ fields: { country: ['France'] } });
      result.current.actions.setSort({ field: 'field:country', direction: 'asc' });
    });
    expect(result.current.filters.fields).toEqual({ country: ['France'] });

    act(() => result.current.actions.toggleEntityType('person'));
    expect(result.current.filters.fields).toEqual({});
    expect(result.current.sort).toEqual({ field: 'updatedAt', direction: 'desc' });
  });

  it('keeps them while the type selection is unchanged', () => {
    const result = useStore();
    act(() => {
      result.current.actions.setFilters({ entityTypes: ['location'] });
      result.current.actions.setFilters({ fields: { country: ['France'] } });
      result.current.actions.setSort({ field: 'field:country', direction: 'desc' });
      result.current.actions.setFilters({ entityTypes: ['location'], status: ['active'] });
    });
    expect(result.current.filters.fields).toEqual({ country: ['France'] });
    expect(result.current.sort.field).toBe('field:country');
  });

  it('a built-in sort survives a type change', () => {
    const result = useStore();
    act(() => {
      result.current.actions.setSort({ field: 'name', direction: 'asc' });
      result.current.actions.toggleEntityType('location');
    });
    expect(result.current.sort).toEqual({ field: 'name', direction: 'asc' });
  });
});

describe('entities store — applying the Filters panel', () => {
  it('keeps the field filters the panel chose for its new type selection', () => {
    const result = useStore();
    act(() => {
      result.current.actions.setSort({ field: 'field:population', direction: 'asc' });
      result.current.actions.applyFilters({
        ...result.current.filters,
        entityTypes: ['location'],
        fields: { country: ['France'] },
      });
    });
    expect(result.current.filters.entityTypes).toEqual(['location']);
    expect(result.current.filters.fields).toEqual({ country: ['France'] });
    // The previous selection's field sort does not carry over.
    expect(result.current.sort).toEqual({ field: 'updatedAt', direction: 'desc' });
  });
});
