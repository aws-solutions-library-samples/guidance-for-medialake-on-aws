/**
 * PlayerContainer plays a live-source asset with the live-source player and never
 * resolves a viewing proxy for it (it has none — `proxy/viewing` alone is a 404).
 * Every other asset still goes to the player its type registers.
 */

import { useEffect } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen } from '@testing-library/react';
import type { Asset } from '../../../types';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

const useAssetPlayback = vi.fn<(id?: string) => { data: undefined; isLoading: boolean }>(() => ({
  data: undefined,
  isLoading: false,
}));
vi.mock('../../../api/playback', () => ({
  useAssetPlayback: (id?: string) => useAssetPlayback(id),
  useSignedLocationUrl: () => ({ data: undefined, isLoading: false }),
  // No version is selected here, so the pinned-version resolve never runs.
  useVersionPlaybackUrl: () => ({ data: undefined, isLoading: false }),
}));

const markPlayerSettled = vi.hoisted(() => vi.fn());
vi.mock('../../../store/assetDetailStore', () => ({
  usePlaybackSelection: () => undefined,
  useAssetDetailActions: () => ({ selectPlaybackFile: vi.fn(), markPlayerSettled }),
}));

/** Whether the registered video stub reports ready on mount. */
const stubReportsReady = vi.hoisted(() => ({ value: false }));

vi.mock('../video/LiveSourcePlayer', () => ({
  default: ({ asset }: { asset: Asset }) => (
    <div data-testid="live-player-stub" data-asset-id={asset.assetId} />
  ),
}));

vi.mock('../../../utils/player-registry', () => {
  const VideoStub = ({ onControlsReady }: { onControlsReady?: (controls: never) => void }) => {
    useEffect(() => {
      if (stubReportsReady.value) onControlsReady?.({} as never);
    }, [onControlsReady]);
    return <div data-testid="video-player-stub" />;
  };
  const ImageStub = () => <div data-testid="image-player-stub" />;
  return {
    PLAYER_REGISTRY: { video: VideoStub, image: ImageStub },
    getPlayerForAssetType: (type: string) => (type === 'image' ? ImageStub : VideoStub),
  };
});

import { PlayerContainer } from '../PlayerContainer';
import { PLAYER_SETTLE_FALLBACK_MS } from '../../../constants';

afterEach(() => {
  cleanup();
  useAssetPlayback.mockClear();
  markPlayerSettled.mockClear();
  stubReportsReady.value = false;
  vi.useRealTimers();
});

const base = {
  assetId: 'asset-1',
  name: 'Studio A',
  type: 'video',
  status: 'active',
  size: 0,
};

describe('PlayerContainer', () => {
  it('plays a live-source asset with the live-source player', async () => {
    const asset = {
      ...base,
      sourceRef: '0b6b3d2e-0000-4000-8000-00000000000a',
      mediaTimeline: {
        start: '1',
        head: '2',
        end: null,
        liveness: 'live',
      },
    } as unknown as Asset;
    render(<PlayerContainer asset={asset} />);

    expect(await screen.findByTestId('live-player-stub')).toHaveAttribute(
      'data-asset-id',
      'asset-1'
    );
    expect(screen.queryByTestId('video-player-stub')).toBeNull();
    // No viewing-proxy resolve for it.
    expect(useAssetPlayback.mock.calls.every(([id]) => id === undefined)).toBe(true);
  });

  it('says a cut is no longer in the store instead of playing it', () => {
    const asset = {
      ...base,
      sourceRef: '0b6b3d2e-0000-4000-8000-00000000000a',
      mediaTimeline: { start: '1', head: '5', end: '5', availableFrom: '5', liveness: 'complete' },
    } as unknown as Asset;
    render(<PlayerContainer asset={asset} />);

    const notice = screen.getByTestId('live-source-gone');
    expect(notice).toHaveTextContent('LIVE_SOURCE.NO_LONGER_IN_STORE');
    expect(notice).toHaveTextContent('LIVE_SOURCE.NO_LONGER_IN_STORE_DESC');
    expect(screen.queryByTestId('live-player-stub')).toBeNull();
  });

  it('still plays a cut whose media is partly in the store', async () => {
    const asset = {
      ...base,
      sourceRef: '0b6b3d2e-0000-4000-8000-00000000000a',
      mediaTimeline: { start: '1', head: '5', end: '5', availableFrom: '4', liveness: 'complete' },
    } as unknown as Asset;
    render(<PlayerContainer asset={asset} />);

    expect(await screen.findByTestId('live-player-stub')).toBeInTheDocument();
    expect(screen.queryByTestId('live-source-gone')).toBeNull();
  });

  it('plays any other video with the registered player', async () => {
    render(<PlayerContainer asset={base as unknown as Asset} />);

    expect(await screen.findByTestId('video-player-stub')).toBeInTheDocument();
    expect(screen.queryByTestId('live-player-stub')).toBeNull();
    expect(useAssetPlayback).toHaveBeenCalledWith('asset-1');
  });
});

describe('PlayerContainer settles the page for its background reads', () => {
  it('when the player reports ready, passing the controls on', async () => {
    stubReportsReady.value = true;
    const onControlsReady = vi.fn();
    render(<PlayerContainer asset={base as unknown as Asset} onControlsReady={onControlsReady} />);

    await screen.findByTestId('video-player-stub');
    expect(markPlayerSettled).toHaveBeenCalledWith('asset-1');
    expect(onControlsReady).toHaveBeenCalledTimes(1);
  });

  it('after the fallback wait when the player never reports ready', () => {
    vi.useFakeTimers();
    render(<PlayerContainer asset={base as unknown as Asset} />);
    expect(markPlayerSettled).not.toHaveBeenCalled();

    act(() => vi.advanceTimersByTime(PLAYER_SETTLE_FALLBACK_MS));

    expect(markPlayerSettled).toHaveBeenCalledWith('asset-1');
  });

  it('at once for a viewer that never reports ready', () => {
    render(<PlayerContainer asset={{ ...base, type: 'image' } as unknown as Asset} />);
    expect(markPlayerSettled).toHaveBeenCalledWith('asset-1');
  });
});
