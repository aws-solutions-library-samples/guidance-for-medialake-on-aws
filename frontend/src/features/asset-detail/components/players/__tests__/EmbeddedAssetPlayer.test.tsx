/**
 * `EmbeddedAssetPlayer` — the asset page's player on another surface (the feature-size
 * entity hero): it opens at `startSeconds` and marks the linked range in its scrubber.
 */
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { PlayerControls } from '@/shared/player';

const asset = { current: undefined as unknown };
vi.mock('../../../api/queries', () => ({
  useAsset: () => ({ data: asset.current }),
}));

/** Props the player container was last rendered with. */
const captured: { current: Record<string, unknown> | null } = { current: null };
vi.mock('../PlayerContainer', () => ({
  PlayerContainer: (props: Record<string, unknown>) => {
    captured.current = props;
    return <div data-testid="player-container" />;
  },
}));

import { EmbeddedAssetPlayer } from '../EmbeddedAssetPlayer';

function makeControls() {
  const seek = vi.fn();
  return { seek, controls: { seek } as unknown as PlayerControls };
}

beforeEach(() => {
  // The seek's retry loop runs on timers; none is advanced, so only the immediate seek
  // is observed.
  vi.useFakeTimers();
  asset.current = { assetId: 'a-1' };
  captured.current = null;
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('EmbeddedAssetPlayer', () => {
  it('shows the poster until the asset has loaded', () => {
    asset.current = undefined;
    render(<EmbeddedAssetPlayer assetId="a-1" poster={<img alt="poster" />} />);
    expect(screen.getByAltText('poster')).toBeInTheDocument();
    expect(screen.queryByTestId('player-container')).toBeNull();
  });

  it('renders the embedded player container with its start and range', () => {
    render(
      <EmbeddedAssetPlayer
        assetId="a-1"
        startSeconds={162}
        endSeconds={351}
        parts={[
          { startSeconds: 162, endSeconds: 240 },
          { startSeconds: 300, endSeconds: 351 },
        ]}
      />
    );
    expect(screen.getByTestId('embedded-asset-player')).toBeInTheDocument();
    expect(captured.current).toMatchObject({ embedded: true, startSeconds: 162 });
    expect(captured.current?.matchSpan).toEqual({
      startSeconds: 162,
      endSeconds: 351,
      parts: [
        { startSeconds: 162, endSeconds: 240 },
        { startSeconds: 300, endSeconds: 351 },
      ],
      kind: 'interview',
    });
  });

  it('asks the player CSS to fill its box, so the bar sits at the box bottom', () => {
    // The hero box is 16:10, 4:5 or 2:3; `omakase-player.css` keys the fill on this.
    render(<EmbeddedAssetPlayer assetId="a-1" startSeconds={162} />);
    expect(screen.getByTestId('embedded-asset-player')).toHaveAttribute('data-player-fit', 'box');
  });

  it('passes no range without an end', () => {
    render(<EmbeddedAssetPlayer assetId="a-1" startSeconds={162} />);
    expect(captured.current?.matchSpan).toBeNull();
  });

  it('seeks to the start once per player instance', () => {
    render(<EmbeddedAssetPlayer assetId="a-1" startSeconds={162} />);
    const onControlsReady = captured.current?.onControlsReady as (c: PlayerControls) => void;

    const first = makeControls();
    act(() => onControlsReady(first.controls));
    expect(first.seek).toHaveBeenCalledTimes(1);
    expect(first.seek).toHaveBeenCalledWith(162);

    // A rebuilt player (a refreshed presigned URL) reports ready again: seek it too.
    const second = makeControls();
    act(() => onControlsReady(second.controls));
    expect(second.seek).toHaveBeenCalledTimes(1);
    expect(second.seek).toHaveBeenCalledWith(162);
  });

  it('reports playback from the player events', () => {
    const onPlayingChange = vi.fn();
    render(<EmbeddedAssetPlayer assetId="a-1" onPlayingChange={onPlayingChange} />);
    const events = captured.current?.events as {
      onPlay: () => void;
      onPause: () => void;
      onEnded: () => void;
    };

    events.onPlay();
    events.onPause();
    events.onEnded();

    expect(onPlayingChange.mock.calls).toEqual([[true], [false], [false]]);
  });
});
