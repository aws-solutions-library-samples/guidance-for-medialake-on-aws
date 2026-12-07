/**
 * Tests for AppearancesSection — where an identity appears, and for how long.
 *
 * The assertions concentrate on the three things a reader could be misled by:
 *
 * * **the ranking**, because a panel that reshuffled between reads would read as a bug in
 *   the numbers rather than in the order;
 * * **the tenant-versus-listed shortfall**, which is real history (the tenant fold includes
 *   assets that have since been deleted) and is stated rather than silently reconciled — a
 *   total that did not match the rows above is exactly what looks like broken arithmetic;
 * * **the absent panel on a deployment that does not do face analysis**, because an empty
 *   card on every person in the library is noise, while a genuine zero is information.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseEntityRollups = vi.fn();
const mockUseAsset = vi.fn();

vi.mock('../api', () => ({
  useEntityRollups: () => mockUseEntityRollups(),
}));

vi.mock('@/features/asset-detail/api/queries', () => ({
  useAsset: (assetId: string) => mockUseAsset(assetId),
}));

vi.mock('@tanstack/react-router', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Link: ({ children, params }: any) => <a href={`/assets/${params?.assetId}`}>{children}</a>,
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    // Echo the key plus its interpolations so an assertion can see both which string was
    // chosen and what was put in it — a bare key echo would pass on the wrong number.
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${JSON.stringify(vars)}` : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/shared/utils', () => ({
  // Deterministic and unit-free: Intl output varies by ICU build, and this suite is about
  // which value reaches the formatter, not how the locale renders it.
  formatDuration: (seconds: number | null | undefined) =>
    seconds == null || !Number.isFinite(seconds) ? '' : `${Math.round(seconds)}s`,
  formatNumber: (value: number) => String(value),
}));

import { AppearancesSection } from './AppearancesSection';

function rollup(dimensionId: string, screenTimeMs: number, appearanceCount = 2) {
  return {
    entityId: 'e-1',
    dimensionType: 'asset',
    dimensionId,
    appearanceCount,
    totalScreenTimeMs: screenTimeMs,
    assetCount: 1,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mockUseAsset.mockReturnValue({ data: undefined });
});

describe('AppearancesSection', () => {
  it('renders one row per asset in the order the server ranked them', () => {
    mockUseEntityRollups.mockReturnValue({
      data: {
        entityId: 'e-1',
        tenant: undefined,
        assets: [rollup('asset-high', 90_000), rollup('asset-low', 1_000)],
      },
      isLoading: false,
      isError: false,
    });

    render(<AppearancesSection entityId="e-1" />);

    const links = screen.getAllByRole('link');
    expect(links.map((link) => link.getAttribute('href'))).toEqual([
      '/assets/asset-high',
      '/assets/asset-low',
    ]);
  });

  it('labels a row by the asset name once it resolves, and by the id until then', () => {
    mockUseEntityRollups.mockReturnValue({
      data: { entityId: 'e-1', assets: [rollup('asset-1', 5_000)] },
      isLoading: false,
      isError: false,
    });
    mockUseAsset.mockReturnValue({ data: { name: 'Evening News' } });

    render(<AppearancesSection entityId="e-1" />);

    expect(screen.getByRole('link', { name: 'Evening News' })).toBeInTheDocument();
  });

  it('falls back to the id when the asset cannot be read', () => {
    mockUseEntityRollups.mockReturnValue({
      data: { entityId: 'e-1', assets: [rollup('asset-gone', 5_000)] },
      isLoading: false,
      isError: false,
    });
    mockUseAsset.mockReturnValue({ data: undefined });

    render(<AppearancesSection entityId="e-1" />);

    // Which asset it was is more useful than a blank row.
    expect(screen.getByRole('link', { name: 'asset-gone' })).toBeInTheDocument();
  });

  it('shows the tenant-wide summary when there is one', () => {
    mockUseEntityRollups.mockReturnValue({
      data: {
        entityId: 'e-1',
        tenant: {
          entityId: 'e-1',
          dimensionType: 'tenant',
          dimensionId: 't-1',
          appearanceCount: 9,
          totalScreenTimeMs: 120_000,
          assetCount: 3,
        },
        assets: [rollup('asset-1', 120_000)],
      },
      isLoading: false,
      isError: false,
    });

    render(<AppearancesSection entityId="e-1" />);

    // `count` selects the plural form: without it the one-asset case read "across 1 assets".
    expect(screen.getByText(/ROLLUPS.SUMMARY/)).toHaveTextContent('"count":3');
    expect(screen.getByText(/ROLLUPS.SUMMARY/)).toHaveTextContent('120s');
  });

  it('states the shortfall when the tenant total exceeds the assets it can list', () => {
    mockUseEntityRollups.mockReturnValue({
      data: {
        entityId: 'e-1',
        tenant: {
          entityId: 'e-1',
          dimensionType: 'tenant',
          dimensionId: 't-1',
          appearanceCount: 9,
          totalScreenTimeMs: 100_000,
          assetCount: 3,
        },
        assets: [rollup('asset-1', 40_000)],
      },
      isLoading: false,
      isError: false,
    });

    render(<AppearancesSection entityId="e-1" />);

    // 60s came from assets that no longer exist. Left unsaid, the summary would look
    // like it disagreed with the list.
    expect(screen.getByText(/ROLLUPS.UNLISTED_HINT/)).toHaveTextContent('60s');
  });

  it('does not claim a shortfall when the totals agree', () => {
    mockUseEntityRollups.mockReturnValue({
      data: {
        entityId: 'e-1',
        tenant: {
          entityId: 'e-1',
          dimensionType: 'tenant',
          dimensionId: 't-1',
          appearanceCount: 2,
          totalScreenTimeMs: 40_000,
          assetCount: 1,
        },
        assets: [rollup('asset-1', 40_000)],
      },
      isLoading: false,
      isError: false,
    });

    render(<AppearancesSection entityId="e-1" />);

    expect(screen.queryByText(/ROLLUPS.UNLISTED_HINT/)).not.toBeInTheDocument();
  });

  it('shows an empty state for an identity nobody has seen on screen', () => {
    mockUseEntityRollups.mockReturnValue({
      data: { entityId: 'e-1', tenant: undefined, assets: [] },
      isLoading: false,
      isError: false,
    });

    render(<AppearancesSection entityId="e-1" />);

    // A successful read of zero appearances is information — somebody created this person
    // by hand and no run has placed them anywhere.
    expect(screen.getByText('ROLLUPS.EMPTY')).toBeInTheDocument();
  });

  it('renders nothing at all when the read fails', () => {
    mockUseEntityRollups.mockReturnValue({ data: undefined, isLoading: false, isError: true });

    const { container } = render(<AppearancesSection entityId="e-1" />);

    // A deployment without the rollup route, or without face analysis, must not grow a
    // permanent error card on every person.
    expect(container).toBeEmptyDOMElement();
  });

  it('shows a loading state rather than an empty one while the read is in flight', () => {
    mockUseEntityRollups.mockReturnValue({ data: undefined, isLoading: true, isError: false });

    render(<AppearancesSection entityId="e-1" />);

    expect(screen.getByText('LOADING')).toBeInTheDocument();
    expect(screen.queryByText('ROLLUPS.EMPTY')).not.toBeInTheDocument();
  });
});
