/**
 * Tests for ComparisonViewers — the COMPARISON layout mode.
 *
 * `ReviewMode.comparison` has been a reserved enum value from the start and has never rendered
 * anything; `identity.merge` is its first real consumer. The tests pin the three properties
 * that make it a layout rather than a fork:
 *
 * * **Two independent panes, each with its own viewer handle.** Locking the playheads together
 *   would move one pane to a timecode that means nothing in it.
 * * **A per-pane URL resolution.** `useAssetPlayback` is a hook, so this only works because
 *   each pane is its own component — a loop in one component would be a hook-order violation.
 * * **Fewer than two contexts renders a stated problem, not half a layout.** Half a comparison
 *   silently answers "are these the same person" with one face.
 */

import { useEffect } from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseAssetPlayback = vi.fn();
const mockResolveViewer = vi.fn();

vi.mock('@/features/asset-detail/api/playback', () => ({
  useAssetPlayback: (assetId?: string) => mockUseAssetPlayback(assetId),
}));

vi.mock('../viewers/registry', () => ({
  resolveViewer: (type?: string | null, format?: string | null) => mockResolveViewer(type, format),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  Spinner: () => <span data-testid="spinner" />,
}));

import { ComparisonViewers } from './ComparisonViewers';
import type { ReviewAsset } from '../../types/review';

function asset(assetId: string, type = 'video'): ReviewAsset {
  return { assetId, role: 'primary', type, subjects: [] };
}

/**
 * A stub viewer that hands its handle back through `handleRef` on mount, as the real viewers
 * do — the timing is the point of the test, so a click-driven stub would prove nothing.
 *
 * Created ONCE, at module scope. A factory called per render would return a new component
 * identity every time, React would unmount and remount the pane, and the mount effect would
 * fire again — an infinite remount loop. The real registry returns a stable (lazy, memoized)
 * component for the same reason, so a per-call stub would also be testing a shape the app
 * never has.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
function StubViewer({ handleRef, asset: viewerAsset }: any) {
  useEffect(() => {
    handleRef?.({ seekTo: vi.fn(), assetId: viewerAsset.assetId });
    return () => handleRef?.(null);
  }, [handleRef, viewerAsset.assetId]);

  return <button data-testid={`viewer-${viewerAsset.assetId}`}>{viewerAsset.url}</button>;
}

beforeEach(() => {
  vi.clearAllMocks();
  mockUseAssetPlayback.mockImplementation((assetId: string) => ({
    data: { url: `https://media.test/${assetId}.mp4`, format: 'mp4' },
  }));
  mockResolveViewer.mockImplementation(() => StubViewer);
});

describe('ComparisonViewers', () => {
  it('renders one pane per evidence context', () => {
    render(<ComparisonViewers assets={[asset('a-left'), asset('a-right')]} />);

    expect(screen.getByTestId('comparison-pane-a-left')).toBeInTheDocument();
    expect(screen.getByTestId('comparison-pane-a-right')).toBeInTheDocument();
  });

  it('resolves a media URL per asset', () => {
    render(<ComparisonViewers assets={[asset('a-left'), asset('a-right')]} />);

    // Per-pane resolution is only possible because each pane is its own component; a loop in
    // one component would be a hook-order violation.
    expect(mockUseAssetPlayback).toHaveBeenCalledWith('a-left');
    expect(mockUseAssetPlayback).toHaveBeenCalledWith('a-right');
  });

  it('resolves a viewer per asset type, so the two sides may differ', () => {
    render(<ComparisonViewers assets={[asset('a-left', 'video'), asset('a-right', 'image')]} />);

    // Comparing a video appearance against an enrolled still is a real case.
    expect(mockResolveViewer).toHaveBeenCalledWith('video', 'mp4');
    expect(mockResolveViewer).toHaveBeenCalledWith('image', 'mp4');
  });

  it('labels the panes with the identities being compared', () => {
    render(
      <ComparisonViewers
        assets={[asset('a-left'), asset('a-right')]}
        labels={['Jane Doe', 'J. Doe (archive)']}
      />
    );

    expect(screen.getByRole('region', { name: 'Jane Doe' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'J. Doe (archive)' })).toBeInTheDocument();
  });

  it('falls back to the asset id when no label is supplied', () => {
    render(<ComparisonViewers assets={[asset('a-left'), asset('a-right')]} />);

    expect(screen.getByRole('region', { name: 'a-left' })).toBeInTheDocument();
  });

  it('reports each pane handle separately, keyed by asset', async () => {
    const onHandle = vi.fn();
    render(<ComparisonViewers assets={[asset('a-left'), asset('a-right')]} onHandle={onHandle} />);

    // One handle per pane is what lets one side seek without moving the other.
    await waitFor(() => {
      expect(onHandle).toHaveBeenCalledWith('a-left', expect.anything());
      expect(onHandle).toHaveBeenCalledWith('a-right', expect.anything());
    });
  });

  it('states the problem rather than rendering half a comparison', () => {
    render(<ComparisonViewers assets={[asset('a-left')]} />);

    // A comparison of one silently answers "are these the same person" with one face. The API
    // is supposed to refuse this shape, so saying so is the useful behaviour.
    expect(screen.getByTestId('comparison-incomplete')).toBeInTheDocument();
    expect(screen.queryByTestId('comparison-pane-a-left')).not.toBeInTheDocument();
  });

  it('states the problem for no contexts at all', () => {
    render(<ComparisonViewers assets={[]} />);
    expect(screen.getByTestId('comparison-incomplete')).toBeInTheDocument();
  });

  it('shows a per-pane empty state when one side has no playable media', () => {
    mockUseAssetPlayback.mockImplementation((assetId: string) =>
      assetId === 'a-right'
        ? { data: { url: '', format: '' } }
        : { data: { url: 'https://media.test/left.mp4', format: 'mp4' } }
    );

    render(<ComparisonViewers assets={[asset('a-left'), asset('a-right')]} />);

    // One unresolvable side must not blank the other: the reviewer can still see what they
    // have, and the missing side says so where it is missing.
    expect(screen.getByTestId('viewer-a-left')).toBeInTheDocument();
    expect(screen.getByText('WORKSPACE.VIEWER.NO_ASSET')).toBeInTheDocument();
  });

  it('renders only the first two contexts', () => {
    render(<ComparisonViewers assets={[asset('a-1'), asset('a-2'), asset('a-3')]} />);

    // Three is not a comparison. Rendering the extra would produce a layout with no decision
    // vocabulary behind it.
    expect(screen.queryByTestId('comparison-pane-a-3')).not.toBeInTheDocument();
  });
});
