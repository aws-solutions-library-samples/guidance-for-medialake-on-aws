/**
 * The Filters panel's field section and the Sort menu read the selected type's fields.
 *
 * With one type selected, each filterable field lists its values with counts and each
 * sortable field becomes a sort option. With none or several, the panel says why there
 * are no fields and the menu offers only the built-in keys.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { renderWithProviders } from '@/test/utils';

const facets = vi.hoisted(() => ({ data: undefined as unknown, isError: false }));
vi.mock('../../api', () => ({
  useEntityFieldFacets: (options: { type?: string }) =>
    options.type ? facets : { data: undefined, isError: false },
  useEntityTypes: () => ({ data: [] }),
}));

import { EntityFieldFilters } from '../EntityFieldFilters';
import { DEFAULT_VISIBLE_LIFECYCLE_STATES } from '../../types';

const LOCATION = {
  total: 3,
  byType: [],
  entityType: 'location',
  matching: 3,
  fields: [
    {
      name: 'country',
      type: 'string',
      filterable: true,
      sortable: false,
      values: [
        { value: 'France', count: 2 },
        { value: 'Spain', count: 1 },
      ],
    },
    { name: 'population', type: 'number', filterable: false, sortable: true, values: [] },
  ],
};

describe('EntityFieldFilters', () => {
  beforeEach(() => {
    facets.data = LOCATION;
    facets.isError = false;
  });

  it('asks for one type when none or several are selected', () => {
    renderWithProviders(
      <EntityFieldFilters
        lifecycleStates={DEFAULT_VISIBLE_LIFECYCLE_STATES}
        entityTypes={['location', 'person']}
        value={{}}
        onChange={vi.fn()}
      />
    );
    expect(screen.getByTestId('entity-field-filters').textContent).toMatch(/one entity type/i);
  });

  it('lists each filterable field with its value counts', () => {
    renderWithProviders(
      <EntityFieldFilters
        lifecycleStates={DEFAULT_VISIBLE_LIFECYCLE_STATES}
        entityTypes={['location']}
        value={{}}
        onChange={vi.fn()}
      />
    );
    expect(screen.getByText('Country')).toBeTruthy();
    expect(screen.getByTestId('entity-field-filter-country-France').textContent).toContain('(2)');
    // Sort-only fields have no value list.
    expect(screen.queryByText('Population')).toBeNull();
  });

  it('toggling a value reports the new selection, and clearing it removes the field', () => {
    const onChange = vi.fn();
    const { rerender } = renderWithProviders(
      <EntityFieldFilters
        lifecycleStates={DEFAULT_VISIBLE_LIFECYCLE_STATES}
        entityTypes={['location']}
        value={{}}
        onChange={onChange}
      />
    );
    fireEvent.click(screen.getByRole('checkbox', { name: /Spain/ }));
    expect(onChange).toHaveBeenLastCalledWith({ country: ['Spain'] });

    rerender(
      <EntityFieldFilters
        lifecycleStates={DEFAULT_VISIBLE_LIFECYCLE_STATES}
        entityTypes={['location']}
        value={{ country: ['Spain'] }}
        onChange={onChange}
      />
    );
    fireEvent.click(screen.getByRole('checkbox', { name: /Spain/ }));
    expect(onChange).toHaveBeenLastCalledWith({});
  });

  it('keeps a selected value that no longer has a count, so it can be cleared', () => {
    renderWithProviders(
      <EntityFieldFilters
        lifecycleStates={DEFAULT_VISIBLE_LIFECYCLE_STATES}
        entityTypes={['location']}
        value={{ country: ['Portugal'] }}
        onChange={vi.fn()}
      />
    );
    expect(screen.getByText('Portugal')).toBeTruthy();
  });

  it('says so when the fields cannot be read', () => {
    facets.isError = true;
    render(
      <EntityFieldFilters
        lifecycleStates={DEFAULT_VISIBLE_LIFECYCLE_STATES}
        entityTypes={['location']}
        value={{}}
        onChange={vi.fn()}
      />
    );
    expect(screen.getByTestId('entity-field-filters').textContent).toMatch(/unavailable/i);
  });
});
