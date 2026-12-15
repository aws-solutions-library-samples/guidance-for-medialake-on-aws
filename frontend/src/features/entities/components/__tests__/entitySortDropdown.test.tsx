/**
 * The Sort menu offers only keys the server can order by: name, the two dates and, with
 * one type selected, that type's sortable metadata fields. Link counts and type are gone
 * because the search projection does not hold them.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, screen, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/test/utils';

const facets = vi.hoisted(() => ({
  data: {
    fields: [
      { name: 'population', type: 'number', filterable: false, sortable: true, values: [] },
      { name: 'country', type: 'string', filterable: true, sortable: false, values: [] },
    ],
  },
}));
vi.mock('../../api', () => ({
  useEntityFieldFacets: (options: { type?: string }) =>
    options.type ? facets : { data: undefined },
  useEntityTypes: () => ({ data: [] }),
}));

import { EntitySortDropdown } from '../EntityListControls';
import { useEntitiesActions } from '../../store';

function openMenu() {
  fireEvent.click(screen.getByTestId('entity-sort-trigger'));
}

describe('EntitySortDropdown', () => {
  beforeEach(() => {
    const { result } = renderHook(() => useEntitiesActions());
    act(() => result.current.resetFilters());
  });

  it('offers the built-in keys only when no single type is selected', async () => {
    renderWithProviders(<EntitySortDropdown />);
    openMenu();
    expect(await screen.findByTestId('entity-sort-field-name')).toBeTruthy();
    expect(screen.getByTestId('entity-sort-field-createdAt')).toBeTruthy();
    expect(screen.getByTestId('entity-sort-field-updatedAt')).toBeTruthy();
    expect(screen.queryByTestId('entity-sort-field-assetCount')).toBeNull();
    expect(screen.queryByTestId('entity-sort-field-type')).toBeNull();
    expect(screen.queryByTestId('entity-sort-field-field:population')).toBeNull();
  });

  it('adds the selected type’s sortable fields, and only those', async () => {
    const { result } = renderHook(() => useEntitiesActions());
    act(() => result.current.setFilters({ entityTypes: ['location'] }));
    renderWithProviders(<EntitySortDropdown />);
    openMenu();
    const option = await screen.findByTestId('entity-sort-field-field:population');
    expect(option.textContent).toContain('Population');
    expect(screen.queryByTestId('entity-sort-field-field:country')).toBeNull();
  });

  it('words the direction as newest or oldest first for a date sort', async () => {
    const { result } = renderHook(() => useEntitiesActions());
    act(() => result.current.setSort({ field: 'updatedAt', direction: 'desc' }));
    renderWithProviders(<EntitySortDropdown />);
    openMenu();
    const toggle = await screen.findByTestId('entity-sort-direction-toggle');
    expect(toggle.textContent).toContain('Newest first');
    fireEvent.click(toggle);
    openMenu();
    expect((await screen.findByTestId('entity-sort-direction-toggle')).textContent).toContain(
      'Oldest first'
    );
  });

  it('keeps the A-Z wording for a name sort', async () => {
    const { result } = renderHook(() => useEntitiesActions());
    act(() => result.current.setSort({ field: 'name', direction: 'asc' }));
    renderWithProviders(<EntitySortDropdown />);
    openMenu();
    expect((await screen.findByTestId('entity-sort-direction-toggle')).textContent).toContain(
      'A-Z'
    );
  });
});
