/**
 * CollectionToolbar — control contract.
 *
 * Two load-bearing assertions:
 *
 * 1. The toolbar only offers sort fields the list route accepts. This used to matter
 *    because an unrecognised query parameter was silently IGNORED, so a control for an
 *    unsupported field looked like it worked and changed nothing. It now matters MORE: the
 *    API rejects an unsupported sort field outright, so offering one turns a page load
 *    into a 400.
 * 2. No control appears twice. View mode is owned by `AppearanceDropdown`; the toolbar
 *    once carried its own icon group writing the same store key, which is two widgets
 *    showing one piece of state and free to disagree.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const m = vi.hoisted(() => ({
  types: [] as { typeId: string; name: string }[],
  typesRead: vi.fn(),
}));

vi.mock('../../api', () => ({
  useCollectionTypes: (...args: unknown[]) => {
    m.typesRead(...args);
    return { data: m.types };
  },
}));

vi.mock('@/shared/components/cards', () => ({
  AppearanceDropdown: () => <div data-testid="appearance" />,
  SortDropdown: ({ availableFields }: { availableFields?: string[] }) => (
    <div data-testid="sort" data-fields={(availableFields ?? []).join(',')} />
  ),
}));

vi.mock('@/shared/components/cards/CollectionFieldsDropdown', () => ({
  CollectionFieldsDropdown: () => <div data-testid="fields" />,
}));

import { CollectionToolbar, COLLECTION_SORT_FIELDS } from '../CollectionToolbar';

const baseProps = {
  search: '',
  onSearchChange: vi.fn(),
  filters: {},
  onFiltersChange: vi.fn(),
};

beforeEach(() => {
  m.types = [{ typeId: 'default', name: 'Default' }];
  vi.clearAllMocks();
});

describe('CollectionToolbar', () => {
  it('names a 403 as expected on its type list read: the filter then offers only "Any"', () => {
    render(<CollectionToolbar {...baseProps} />);
    expect(m.typesRead).toHaveBeenCalledWith(undefined, { expectedStatuses: [403] });
  });

  it('offers only sort fields the list route accepts', () => {
    // The route accepts name, createdAt and updatedAt (each optionally descending).
    // Anything else is a 400 rather than a silent default.
    expect(COLLECTION_SORT_FIELDS).toEqual(['name', 'dateCreated', 'dateModified']);
  });

  it('restricts the shared sort control to those fields', () => {
    render(<CollectionToolbar {...baseProps} />);
    expect(screen.getByTestId('sort')).toHaveAttribute(
      'data-fields',
      'name,dateCreated,dateModified'
    );
  });

  it('uses the shared appearance and fields dropdowns', () => {
    render(<CollectionToolbar {...baseProps} />);
    expect(screen.getByTestId('appearance')).toBeInTheDocument();
    expect(screen.getByTestId('fields')).toBeInTheDocument();
  });

  it('carries no view-mode control of its own', () => {
    // AppearanceDropdown owns view mode. A second control on the same store key is two
    // places showing one state.
    render(<CollectionToolbar {...baseProps} />);
    expect(screen.queryByTestId('view-mode-toggle')).not.toBeInTheDocument();
  });

  it('carries no ownership scope control', () => {
    render(<CollectionToolbar {...baseProps} />);
    expect(screen.queryByTestId('collections-scope-all')).not.toBeInTheDocument();
    expect(screen.queryByTestId('collections-scope-mine')).not.toBeInTheDocument();
    expect(screen.queryByTestId('collections-scope-shared')).not.toBeInTheDocument();
  });

  it('reports how many filters are active so one is never invisible', () => {
    render(<CollectionToolbar {...baseProps} filters={{ typeId: 'default', rootOnly: true }} />);
    expect(screen.getByTestId('collections-filters-trigger')).toHaveTextContent('2');
  });

  it('offers "show deleted" among the filters and reports the change', async () => {
    const user = userEvent.setup();
    const onShowDeletedChange = vi.fn();
    render(<CollectionToolbar {...baseProps} onShowDeletedChange={onShowDeletedChange} />);

    await user.click(screen.getByTestId('collections-filters-trigger'));
    await user.click(screen.getByTestId('collections-filter-show-deleted'));

    expect(onShowDeletedChange).toHaveBeenCalledWith(true);
  });

  it('counts "show deleted" as an active filter and clears it on reset', async () => {
    const user = userEvent.setup();
    const onFiltersChange = vi.fn();
    const onShowDeletedChange = vi.fn();
    render(
      <CollectionToolbar
        {...baseProps}
        onFiltersChange={onFiltersChange}
        showDeleted
        onShowDeletedChange={onShowDeletedChange}
      />
    );
    expect(screen.getByTestId('collections-filters-trigger')).toHaveTextContent('1');

    await user.click(screen.getByTestId('collections-filters-trigger'));
    await user.click(screen.getByTestId('collections-filters-reset'));

    expect(onFiltersChange).toHaveBeenCalledWith({});
    expect(onShowDeletedChange).toHaveBeenCalledWith(false);
  });

  it('leaves "show deleted" out where the caller has no tree to apply it to', async () => {
    const user = userEvent.setup();
    render(<CollectionToolbar {...baseProps} />);

    await user.click(screen.getByTestId('collections-filters-trigger'));

    expect(screen.queryByTestId('collections-filter-show-deleted')).not.toBeInTheDocument();
  });

  it('shows no filter count when nothing is filtered', () => {
    render(<CollectionToolbar {...baseProps} />);
    expect(screen.getByTestId('collections-filters-trigger')).not.toHaveTextContent('0');
  });

  it('offers a clear control only when there is search text', async () => {
    const user = userEvent.setup();
    const onSearchChange = vi.fn();
    const { rerender } = render(<CollectionToolbar {...baseProps} />);
    expect(screen.queryByTestId('collections-search-clear')).not.toBeInTheDocument();

    rerender(<CollectionToolbar {...baseProps} search="brand" onSearchChange={onSearchChange} />);
    await user.click(screen.getByTestId('collections-search-clear'));
    expect(onSearchChange).toHaveBeenCalledWith('');
  });

  it('marks the count as a floor while further pages remain', () => {
    render(<CollectionToolbar {...baseProps} resultCount={50} resultCountIsPartial />);
    // The exact wording is the translation's business; that it DIFFERS from the settled
    // count is the contract, because 50-of-many presented as "50 collections" is wrong.
    expect(screen.getByTestId('collections-count').textContent).not.toBe('50 collections');
  });

  it('states an exact count once everything is loaded', () => {
    render(<CollectionToolbar {...baseProps} resultCount={7} />);
    expect(screen.getByTestId('collections-count')).toHaveTextContent('7');
  });

  it('omits the count entirely while loading', () => {
    render(<CollectionToolbar {...baseProps} />);
    expect(screen.queryByTestId('collections-count')).not.toBeInTheDocument();
  });
});
