/**
 * SearchFilterChips — the active-filter row and its clear-all.
 *
 * The facet panel shows what COULD be filtered; nothing showed what IS filtered once you
 * scrolled past it, and `resetFilters` had no caller at all — so a user looking at 3
 * results out of 40k had no single place to read why, and no one action to undo it.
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

import { SearchFilterChips } from '../components/SearchFilterChips';
import type { SearchFacets } from '../types';

const facets: SearchFacets = {
  asset_type: { control: 'multiselect', label: 'Media type', values: [] },
  duration: { control: 'range', label: null, range: { min: 0, max: 99 } },
};

function renderChips(over: Partial<React.ComponentProps<typeof SearchFilterChips>> = {}) {
  const props = {
    facets,
    facetValues: {} as Record<string, string[]>,
    facetRanges: {} as Record<string, { min?: string; max?: string }>,
    onRemoveValue: vi.fn(),
    onRemoveRange: vi.fn(),
    onClearAll: vi.fn(),
    ...over,
  };
  render(<SearchFilterChips {...props} />);
  return props;
}

afterEach(cleanup);

describe('SearchFilterChips', () => {
  it('renders nothing when no filter is active', () => {
    // An always-present empty bar would take vertical space to say "nothing".
    renderChips();
    expect(screen.queryByTestId('search-filter-chips')).toBeNull();
  });

  it('renders one chip per selected value, not one per field', () => {
    renderChips({ facetValues: { asset_type: ['video', 'image'] } });
    expect(screen.getByTestId('search-filter-chip-asset_type-video')).toBeTruthy();
    expect(screen.getByTestId('search-filter-chip-asset_type-image')).toBeTruthy();
  });

  it("labels a chip with the SERVER's facet label, not the raw field id", () => {
    renderChips({ facetValues: { asset_type: ['video'] } });
    expect(screen.getByTestId('search-filter-chip-asset_type-video').textContent).toContain(
      'Media type'
    );
  });

  it('falls back to a humanized id when the server sent no label', () => {
    // A blank label arrives as `null`/`""` from a binding with no logical name. The
    // humanized id is honest; an empty chip is not.
    renderChips({ facetRanges: { duration: { min: '5' } } });
    expect(screen.getByTestId('search-filter-chip-duration').textContent).toContain('Duration');
  });

  it('names the FIELD as well as the value, because two facets can share a value', () => {
    renderChips({ facetValues: { asset_type: ['active'] } });
    const chip = screen.getByTestId('search-filter-chip-asset_type-active');
    expect(chip.textContent).toContain('Media type');
    expect(chip.textContent).toContain('active');
  });

  it('shows an open-ended range as unbounded rather than inventing the other bound', () => {
    renderChips({ facetRanges: { duration: { min: '5' } } });
    expect(screen.getByTestId('search-filter-chip-duration').textContent).toContain(
      'FILTERS.UNBOUNDED'
    );
  });

  it('ignores a range entry with no bounds at all', () => {
    renderChips({ facetRanges: { duration: {} } });
    expect(screen.queryByTestId('search-filter-chips')).toBeNull();
  });

  it('names a translated value the same way in the chip and its remove button', () => {
    // Found live: the chip read "Storage tier: Offline" while its remove button was
    // announced as "…: offline", the raw keyword.
    renderChips({ facetValues: { 'asset.storageTier': ['offline'] } });
    const chip = screen.getByTestId('search-filter-chip-asset.storageTier-offline');
    expect(chip.textContent).toContain('STORAGE_TIER.OFFLINE');
    expect(
      screen.getByRole('button', { name: /^FILTERS\.REMOVE_CHIP .* assets:STORAGE_TIER\.OFFLINE/ })
    ).toBeTruthy();
  });

  it('removes a single value through onRemoveValue', async () => {
    const props = renderChips({ facetValues: { asset_type: ['video'] } });
    await userEvent.click(
      screen.getByTestId('search-filter-chip-asset_type-video').querySelector('button')!
    );
    expect(props.onRemoveValue).toHaveBeenCalledWith('asset_type', 'video');
  });

  it('clears a range through onRemoveRange', async () => {
    const props = renderChips({ facetRanges: { duration: { min: '5', max: '9' } } });
    await userEvent.click(
      screen.getByTestId('search-filter-chip-duration').querySelector('button')!
    );
    expect(props.onRemoveRange).toHaveBeenCalledWith('duration');
  });

  it('offers clear-all whenever anything is active', async () => {
    const props = renderChips({ facetValues: { asset_type: ['video'] } });
    await userEvent.click(screen.getByTestId('search-filters-clear-all'));
    expect(props.onClearAll).toHaveBeenCalledTimes(1);
  });

  it('names the filter each close button drops, not just "Remove"', async () => {
    // `Chip` warns about this in its own prop docs. A dozen chips can be on screen across three
    // lists, and the default leaves every close button called "Remove" — a run of indistinguishable
    // buttons with no way to tell which filter each one clears.
    renderChips({ facetValues: { asset_type: ['video', 'audio'] } });
    const labels = screen
      .getAllByRole('button')
      .map((b) => b.getAttribute('aria-label'))
      .filter((l): l is string => !!l && /video|audio/i.test(l));
    expect(labels).toHaveLength(2);
    expect(new Set(labels).size).toBe(2);
  });

  it('takes a caption and an aria-label, so staged and applied rows are tellable apart', () => {
    // Same component in two places: the bar shows what WILL be applied, the header shows what IS.
    // Two live regions announcing "Active filters" for two different sets is worse than one.
    renderChips({
      facetValues: { asset_type: ['video'] },
      caption: 'Filters to apply',
      ariaLabel: 'Filters to apply',
      testId: 'staged-chips',
    });
    const region = screen.getByTestId('staged-chips');
    expect(region.getAttribute('aria-label')).toBe('Filters to apply');
    expect(region.textContent).toContain('Filters to apply');
  });

  it('announces itself as a live region, since removing a chip changes the results', () => {
    renderChips({ facetValues: { asset_type: ['video'] } });
    expect(screen.getByTestId('search-filter-chips').getAttribute('role')).toBe('status');
  });
});
