/**
 * EntityToolbar — one desktop row, two explicit tablet rows.
 *
 * The query row owns search and its honest loaded/final count. The controls row
 * owns narrowing and view controls. At 800px and below those groups stack rather
 * than compressing search or clipping Appearance.
 */

import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { EntityToolbar } from '../EntityToolbar';
import type { EntityIdentity } from '../../view-renderer/identity';

vi.mock('../../api', () => ({
  useEntityTypes: () => ({
    data: [
      { id: 'person', pluralDisplayName: 'People', icon: 'user' },
      { id: 'episode', pluralDisplayName: 'Episodes', icon: 'film' },
    ],
  }),
  useEntityFieldFacets: () => ({ data: undefined }),
}));

const identity = {
  slug: 'person',
  label: 'Person',
  icon: 'user',
  isKnown: true,
  presentation: { titleField: 'name', listColumns: ['name', 'identityKind'] },
} as EntityIdentity;

const groups = [{ typeId: 'person', identity }];

function renderToolbar(props: Partial<Parameters<typeof EntityToolbar>[0]> = {}) {
  return render(<EntityToolbar fieldGroups={groups} {...props} />);
}

describe('the responsive control layout', () => {
  it('keeps search/count and filter/view controls in their own semantic rows', () => {
    renderToolbar({ resultCount: 7 });
    const queryRow = screen.getByTestId('entity-toolbar-query-row');
    const controlsRow = screen.getByTestId('entity-toolbar-controls-row');

    expect(within(queryRow).getByTestId('entity-search-input')).toBeInTheDocument();
    expect(within(queryRow).getByTestId('entity-count')).toBeInTheDocument();
    expect(within(controlsRow).getByTestId('entity-type-filter-trigger')).toBeInTheDocument();
    expect(within(controlsRow).getByTestId('entity-filters-trigger')).toBeInTheDocument();
    expect(within(controlsRow).getByTestId('entity-fields-dropdown-trigger')).toBeInTheDocument();
    expect(within(controlsRow).getByTestId('entity-sort-trigger')).toBeInTheDocument();
    expect(within(controlsRow).getByTestId('appearance-dropdown-trigger')).toBeInTheDocument();
  });

  it('stacks the two groups at 800px and lets controls wrap rightward', () => {
    renderToolbar();

    expect(screen.getByTestId('entity-toolbar').className).toContain('max-[801px]:grid-cols-1');
    const controls = screen.getByTestId('entity-toolbar-controls-row');
    expect(controls.className).toContain('max-[801px]:flex-wrap');
    expect(controls.className).toContain('max-[801px]:justify-end');
  });

  it('does not hold the page’s primary action', () => {
    renderToolbar();
    expect(screen.queryByTestId('entity-add')).not.toBeInTheDocument();
  });
});

describe('the result count', () => {
  it('labels a partial cursor result as loaded and announces updates politely', () => {
    renderToolbar({ resultCount: 7, hasMoreResults: true });

    const count = screen.getByTestId('entity-count');
    expect(count).toHaveTextContent('7 entities loaded');
    expect(count).toHaveAttribute('aria-live', 'polite');
  });

  it('uses the final count wording once pagination is exhausted', () => {
    renderToolbar({ resultCount: 7, hasMoreResults: false });

    expect(screen.getByTestId('entity-count')).toHaveTextContent('7 entities');
    expect(screen.getByTestId('entity-count')).not.toHaveTextContent('loaded');
  });

  it('is absent while loading rather than rendering zero', () => {
    renderToolbar({ resultCount: undefined });
    expect(screen.queryByTestId('entity-count')).not.toBeInTheDocument();
  });
});

describe('search', () => {
  it('offers a clear button only once there is something to clear', async () => {
    const user = userEvent.setup();
    renderToolbar();

    expect(screen.queryByTestId('entity-search-clear')).not.toBeInTheDocument();
    await user.type(screen.getByTestId('entity-search-input'), 'ada');
    expect(screen.getByTestId('entity-search-clear')).toBeInTheDocument();
  });
});
