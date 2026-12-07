/**
 * SearchFilterModal — the facet panel's new home.
 *
 * The panel behaviour itself is covered by SearchFacetPanel.test; these tests only pin the
 * container contract: it is gated on `isOpen`, it hosts the real panel with the facets and
 * handlers it was given, and a value toggle still reaches the same URL patcher the removed
 * column used. That last point is the whole reason the move is safe — only the container
 * changed, not the wiring.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

import { SearchFilterModal } from '../components/SearchFilterModal';
import type { SearchFacets } from '../types';

const facets: SearchFacets = {
  type: {
    control: 'multiselect',
    fieldType: 'enum',
    values: [
      { value: 'video', count: 12 },
      { value: 'image', count: 5 },
    ],
  },
};

const noop = () => {};

function renderModal(overrides: Partial<React.ComponentProps<typeof SearchFilterModal>> = {}) {
  return render(
    <SearchFilterModal
      isOpen
      onClose={noop}
      facets={facets}
      facetValues={{}}
      facetRanges={{}}
      facetPresence={{}}
      onToggleValue={noop}
      onSetRange={noop}
      {...overrides}
    />
  );
}

afterEach(cleanup);

describe('SearchFilterModal', () => {
  it('renders the facet panel when open', () => {
    renderModal();
    // The panel keeps its own testid, so this proves the modal hosts the REAL panel rather
    // than a placeholder — the thing the search-bar button used to open.
    expect(screen.getByTestId('search-facets')).toBeInTheDocument();
    expect(screen.getByText('video')).toBeInTheDocument();
  });

  it('renders nothing when closed', () => {
    renderModal({ isOpen: false });
    expect(screen.queryByTestId('search-facets')).not.toBeInTheDocument();
  });

  it('forwards a value toggle to the same handler the column used', async () => {
    // The move must not change what a facet click does: it still calls onToggleValue with
    // (field, value), which the route turns into a URL patch. Different container, identical
    // effect.
    const onToggleValue = vi.fn();
    renderModal({ onToggleValue });

    await userEvent.click(screen.getByText('video'));

    expect(onToggleValue).toHaveBeenCalledWith('type', 'video');
  });
});
