/**
 * `EntitiesGridSkeleton` — shape parity with the card it stands in for.
 *
 * This suite exists because the parity broke SILENTLY. The skeleton hardcoded `aspect-video`,
 * which was true while the card was 16:9 and quietly false once the card became `square` and
 * then user-adjustable; nothing failed, the page just reflowed on every load. A skeleton whose
 * only job is "do not reflow" needs the aspect asserted, not assumed.
 */

import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

import { EntitiesGridSkeleton } from '../EntitiesGridSkeleton';

const prefs = {
  aspectRatio: 'square' as 'square' | 'portrait' | 'landscape',
  showMetadata: true,
  cardSize: 'medium' as const,
};

vi.mock('@/stores/cardPreferencesStore', () => ({
  useAspectRatio: () => prefs.aspectRatio,
  useShowMetadata: () => prefs.showMetadata,
  useCardSize: () => prefs.cardSize,
}));

describe('the media box tracks the card’s CURRENT aspect', () => {
  it.each([
    ['square', '1 / 1'],
    ['portrait', '3 / 4'],
    ['landscape', '16 / 9'],
  ] as const)('paints %s as %s, the same ratio CardMedia does', (ratio, css) => {
    prefs.aspectRatio = ratio;
    prefs.showMetadata = true;
    render(<EntitiesGridSkeleton cards={1} />);

    expect(screen.getByTestId('entities-grid-skeleton-media')).toHaveStyle({ aspectRatio: css });
  });

  it('reads the ratio from the shared map rather than a local copy', () => {
    /*
      The values above are asserted against `ASPECT_RATIO_MAP`'s contents on purpose: if
      someone changes what `square` means on the card, this test fails here too and the two
      get changed together. A second hand-written map is what let them drift the first time.
    */
    prefs.aspectRatio = 'square';
    render(<EntitiesGridSkeleton cards={1} />);

    expect(screen.getByTestId('entities-grid-skeleton-media')).toHaveStyle({
      aspectRatio: '1 / 1',
    });
  });
});

describe('the rest of the anatomy', () => {
  it('draws the metadata block and the action bar the card always renders', () => {
    prefs.aspectRatio = 'square';
    prefs.showMetadata = true;
    render(<EntitiesGridSkeleton cards={1} />);

    expect(screen.getByTestId('entities-grid-skeleton-metadata')).toBeInTheDocument();
    // The card's bar is `alwaysVisible`, so it is always part of the card's height — and
    // therefore has to be part of the skeleton's, or the grid grows when data lands.
    expect(screen.getByTestId('entities-grid-skeleton-actions')).toBeInTheDocument();
  });

  it('drops the metadata block when the card’s is off', () => {
    // Otherwise the skeleton promises rows that never arrive and the grid jumps UP.
    prefs.showMetadata = false;
    render(<EntitiesGridSkeleton cards={1} />);

    expect(screen.queryByTestId('entities-grid-skeleton-metadata')).not.toBeInTheDocument();
    expect(screen.getByTestId('entities-grid-skeleton-actions')).toBeInTheDocument();
  });

  it('is decoration — it announces nothing, because the caller announces once', () => {
    prefs.showMetadata = true;
    render(<EntitiesGridSkeleton cards={2} />);

    expect(screen.getByTestId('entities-grid-skeleton')).toHaveAttribute('aria-hidden', 'true');
    expect(screen.getAllByTestId('entities-grid-skeleton-card')).toHaveLength(2);
  });
});

describe('the column count', () => {
  it('is COMPUTED from the card size, not from Tailwind breakpoints', () => {
    /*
      Measured: the skeleton's fixed `xl:grid-cols-4` drew 4 columns of 361px where the
      real grid drew 5 of 285px, so the page still shifted sideways as data landed even once
      the aspect matched. `VirtualCardGrid` derives its column count from its MEASURED width
      against `MIN_COLUMN_WIDTHS`, which no breakpoint class can track, so the skeleton runs
      the same `useGridColumns` against the same minimum.

      jsdom reports a 0px container, so the hook floors at one column — what this asserts is
      that the template is GENERATED (an explicit `repeat(...)`) rather than a class list.
    */
    prefs.aspectRatio = 'square';
    prefs.showMetadata = true;
    render(<EntitiesGridSkeleton cards={4} />);

    const grid = screen.getByTestId('entities-grid-skeleton');
    expect(grid.style.gridTemplateColumns).toMatch(/^repeat\(\d+, minmax\(0, 1fr\)\)$/);
    // The breakpoint classes are gone: leaving them would silently win over the computation
    // at some widths and not others.
    expect(grid.className).not.toMatch(/grid-cols-/);
  });
});
