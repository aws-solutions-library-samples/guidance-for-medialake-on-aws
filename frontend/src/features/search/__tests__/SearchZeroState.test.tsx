/**
 * SearchZeroState — the rendered recovery panel.
 *
 * `zero-state.test.ts` covers which options apply. This covers that each one is reachable and
 * calls back with what the route needs, and that the panel reuses the results page's own
 * `SearchFilterChips` rather than a copy — a chip labelled or behaving differently here would
 * be a chip the user cannot trace back to the control they set.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

import { SearchZeroState } from '../components/SearchZeroState';
import { buildZeroState } from '../zero-state';
import type { SearchFacets } from '../types';

const TAGS = 'fld-system-asset-tags';

const facets: SearchFacets = {
  [TAGS]: { control: 'multiselect', label: 'Tags', values: [] },
};

afterEach(cleanup);

function renderPanel(
  over: Partial<React.ComponentProps<typeof SearchZeroState>> = {},
  modelArgs: Parameters<typeof buildZeroState>[0] = {
    query: 'sunset concert',
    facetValues: { [TAGS]: ['live'] },
    facetRanges: {},
    implicitOperator: 'and',
    hasHistory: true,
  }
) {
  const props = {
    model: buildZeroState(modelArgs),
    query: modelArgs.query,
    facets,
    facetValues: modelArgs.facetValues,
    facetRanges: modelArgs.facetRanges,
    onRemoveValue: vi.fn(),
    onRemoveRange: vi.fn(),
    onClearFilters: vi.fn(),
    onRelaxToAny: vi.fn(),
    onOpenRecent: vi.fn(),
    ...over,
  };
  render(<SearchZeroState {...props} />);
  return props;
}

describe('the panel names its cause', () => {
  it('exposes the cause so a test or a visual check can tell the states apart', () => {
    renderPanel();
    expect(screen.getByTestId('search-zero-state')).toHaveAttribute('data-cause', 'filters');
  });

  it('renders the empty-library state with no recovery actions', () => {
    renderPanel({}, { query: '', facetValues: {}, facetRanges: {} });
    expect(screen.getByTestId('search-zero-state')).toHaveAttribute('data-cause', 'emptyLibrary');
    expect(screen.queryByTestId('search-zero-state-clear-filters')).not.toBeInTheDocument();
    expect(screen.queryByTestId('search-zero-state-relax')).not.toBeInTheDocument();
  });
});

describe('filters', () => {
  it('clears them all', async () => {
    const props = renderPanel();
    await userEvent.click(screen.getByTestId('search-zero-state-clear-filters'));
    expect(props.onClearFilters).toHaveBeenCalledOnce();
  });

  it('removes one value through the shared chips, so narrowing can be relaxed a step at a time', async () => {
    const props = renderPanel();
    // The chip's own close button, matching how `SearchFilterChips.test.tsx` drives it.
    await userEvent.click(
      screen.getByTestId(`search-filter-chip-${TAGS}-live`).querySelector('button')!
    );
    expect(props.onRemoveValue).toHaveBeenCalledWith(TAGS, 'live');
  });

  it('shows no filter affordance when none are set', () => {
    renderPanel(
      {},
      { query: 'sunset concert', facetValues: {}, facetRanges: {}, implicitOperator: 'and' }
    );
    expect(screen.queryByTestId('search-zero-state-filters')).not.toBeInTheDocument();
  });
});

describe('relaxation', () => {
  it('calls back with the REWRITTEN query, so the route does not re-derive it', async () => {
    const props = renderPanel();
    await userEvent.click(screen.getByTestId('search-zero-state-relax'));
    expect(props.onRelaxToAny).toHaveBeenCalledWith('sunset, concert');
  });

  it('is absent under an OR implicit operator', () => {
    renderPanel(
      {},
      { query: 'sunset concert', facetValues: {}, facetRanges: {}, implicitOperator: 'or' }
    );
    expect(screen.queryByTestId('search-zero-state-relax')).not.toBeInTheDocument();
  });
});

describe("the server's own explanation", () => {
  it('is shown when there is one', () => {
    renderPanel(
      {},
      {
        query: 'sunset',
        facetValues: {},
        facetRanges: {},
        degradations: [{ userVisible: true, detail: 'a facet could not be bound' }],
      }
    );
    expect(screen.getByTestId('search-zero-state-explanations')).toHaveTextContent(
      'a facet could not be bound'
    );
  });

  it('is absent when the server reported nothing user-visible', () => {
    renderPanel({}, { query: 'sunset', facetValues: {}, facetRanges: {} });
    expect(screen.queryByTestId('search-zero-state-explanations')).not.toBeInTheDocument();
  });
});

describe('the way out', () => {
  it('offers recent searches when history exists', async () => {
    const props = renderPanel();
    await userEvent.click(screen.getByTestId('search-zero-state-recent'));
    expect(props.onOpenRecent).toHaveBeenCalledOnce();
  });

  it('is hidden when the caller supplies no handler', () => {
    renderPanel({ onOpenRecent: undefined });
    expect(screen.queryByTestId('search-zero-state-recent')).not.toBeInTheDocument();
  });

  it('is hidden when the user has no history', () => {
    renderPanel({}, { query: 'sunset', facetValues: {}, facetRanges: {}, hasHistory: false });
    expect(screen.queryByTestId('search-zero-state-recent')).not.toBeInTheDocument();
  });
});
