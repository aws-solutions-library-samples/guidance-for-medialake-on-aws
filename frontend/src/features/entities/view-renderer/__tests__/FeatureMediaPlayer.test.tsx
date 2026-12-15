/**
 * `FeatureMediaPlayer` — the feature-size header's own player, against a fake
 * `useOmakasePlayer` (a real player needs a browser and media; the browser run lives in the
 * results harness). What is pinned here is the wiring the page owns:
 *
 * - the shared player foundation and theme per media kind;
 * - the span rule fed from the player's events (cue on ready once, stop at the end);
 * - the standalone control bar for that kind, below the frame;
 * - an error state instead of a dead player.
 */
import { act, cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const h = vi.hoisted(() => ({
  options: [] as Array<Record<string, unknown>>,
  seek: vi.fn(),
  pause: vi.fn(),
  state: { isReady: false, error: null as string | null, currentTime: 0 },
  controlBarProps: [] as Array<Record<string, unknown>>,
  playbackError: false,
  playback: null as Record<string, unknown> | null,
  playbackArgs: [] as unknown[][],
  tamsMediaStartTime: null as number | null,
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('@/shared/player', async () => {
  const timeStore = {
    getState: () => ({ currentTime: h.state.currentTime, duration: 30 }),
  };
  return {
    DEFAULT_PLAYBACK_RATES: [0.5, 1, 2],
    usePlayerDuration: () => 30,
    useOmakasePlayer: (options: Record<string, unknown>) => {
      h.options.push(options);
      return {
        containerRef: { current: null },
        controls: { seek: h.seek, pause: h.pause },
        timeStore,
        isReady: h.state.isReady,
        error: h.state.error,
        markerBarHost: null,
        controlBarHost: null,
        tamsMediaStartTime: h.tamsMediaStartTime,
      };
    },
  };
});
vi.mock('@/shared/player/controlBar/PlayerControlBar', () => ({
  PlayerControlBar: (props: Record<string, unknown>) => {
    h.controlBarProps.push(props);
    return <div data-testid="control-bar" data-media={String(props.media)} />;
  },
}));
vi.mock('@/shared/player/useMarkerPalette', () => ({ useMarkerPalette: () => ({}) }));
vi.mock('@/features/asset-detail/api/queries', () => ({
  useAsset: () => ({ data: { type: 'video', typeMetadata: { frameRate: 25 } } }),
}));
vi.mock('@/features/asset-detail/api/playback', () => ({
  useAssetPlayback: (...args: unknown[]) => {
    h.playbackArgs.push(args);
    return h.playbackError
      ? { data: undefined, isError: true }
      : {
          data: h.playback ?? { url: 'https://cdn/a.mp4', format: 'mp4' },
          isError: false,
        };
  },
  useScrubThumbnailUrl: () => ({ data: '' }),
}));
vi.mock('@byomakase/omakase-player/dist/omakase-player.css', () => ({}));

const { FeatureMediaPlayer } = await import('../FeatureMediaPlayer');

type Kind = 'video' | 'audio';
function renderPlayer(
  kind: Kind = 'video',
  span: { cueSeconds?: number; cueEndSeconds?: number } = { cueSeconds: 10, cueEndSeconds: 14 }
) {
  return render(
    <FeatureMediaPlayer
      art={{ kind, assetId: 'a-9', ...span }}
      title="Budget interview"
      posterUrl="/poster.webp"
      renderFrame={(player) => <div data-testid="frame">{player}</div>}
    />
  );
}
interface CapturedOptions extends Record<string, unknown> {
  events: {
    onPlay: () => void;
    onTimeUpdate: (time: number) => void;
  };
}
const lastOptions = () => h.options[h.options.length - 1] as CapturedOptions;

beforeEach(() => {
  h.options.length = 0;
  h.controlBarProps.length = 0;
  h.seek.mockReset();
  h.pause.mockReset();
  h.state = { isReady: false, error: null, currentTime: 0 };
  h.playbackError = false;
  h.playback = null;
  h.playbackArgs.length = 0;
  h.tamsMediaStartTime = null;
});
afterEach(cleanup);

describe('FeatureMediaPlayer', () => {
  it('builds a DEFAULT-theme video player with its controls outside and no floating time', () => {
    renderPlayer('video');
    expect(lastOptions()).toMatchObject({
      url: 'https://cdn/a.mp4',
      theme: 'default',
      frameRate: 25,
      autoPlay: false,
      floatingTime: false,
      poster: '/poster.webp',
      themeConfig: { controlBarVisibility: 'fullscreen-only', skipSeconds: 10 },
    });
    // Loads paused and unmuted: no `initialMuted`.
    expect(lastOptions().initialMuted).toBeUndefined();
    expect(screen.getByTestId('control-bar')).toHaveAttribute('data-media', 'video');
  });

  it('builds the AUDIO theme (waveform) with its own bar off and the audio control set', () => {
    renderPlayer('audio');
    expect(lastOptions()).toMatchObject({
      theme: 'audio',
      themeConfig: { controlBarVisibility: 'disabled', audioPlayerSize: 'full' },
    });
    expect(lastOptions().poster).toBeUndefined();
    expect(screen.getByTestId('control-bar')).toHaveAttribute('data-media', 'audio');
  });

  it('cues to the in point once, when the player is first ready', () => {
    const view = renderPlayer();
    expect(h.seek).not.toHaveBeenCalled();
    h.state.isReady = true;
    view.rerender(
      <FeatureMediaPlayer
        art={{ kind: 'video', assetId: 'a-9', cueSeconds: 10, cueEndSeconds: 14 }}
        title="Budget interview"
        posterUrl="/poster.webp"
        renderFrame={(player) => <div data-testid="frame">{player}</div>}
      />
    );
    expect(h.seek).toHaveBeenCalledWith(10);
    // A refreshed signature re-readies the same media: no second cue.
    h.seek.mockReset();
    h.state.isReady = false;
    view.rerender(
      <FeatureMediaPlayer
        art={{ kind: 'video', assetId: 'a-9', cueSeconds: 10, cueEndSeconds: 14 }}
        title="Budget interview"
        posterUrl="/poster.webp"
        renderFrame={(player) => <div data-testid="frame">{player}</div>}
      />
    );
    h.state.isReady = true;
    view.rerender(
      <FeatureMediaPlayer
        art={{ kind: 'video', assetId: 'a-9', cueSeconds: 10, cueEndSeconds: 14 }}
        title="Budget interview"
        posterUrl="/poster.webp"
        renderFrame={(player) => <div data-testid="frame">{player}</div>}
      />
    );
    expect(h.seek).not.toHaveBeenCalled();
  });

  it('stops at the out point when playback started inside the span', () => {
    renderPlayer();
    const { events } = lastOptions();
    h.state.currentTime = 10;
    act(() => events.onPlay());
    act(() => events.onTimeUpdate(12));
    expect(h.pause).not.toHaveBeenCalled();
    act(() => events.onTimeUpdate(14));
    expect(h.pause).toHaveBeenCalledOnce();
    expect(h.seek).toHaveBeenCalledWith(14);
  });

  it('lets playback the viewer started outside the span run on', () => {
    renderPlayer();
    const { events } = lastOptions();
    h.state.currentTime = 20;
    act(() => events.onPlay());
    act(() => events.onTimeUpdate(25));
    expect(h.pause).not.toHaveBeenCalled();
  });

  it('enforces nothing for an entity with no span on its asset', () => {
    renderPlayer('video', {});
    const { events } = lastOptions();
    act(() => events.onPlay());
    act(() => events.onTimeUpdate(1000));
    expect(h.pause).not.toHaveBeenCalled();
    expect(h.seek).not.toHaveBeenCalled();
  });

  describe('live-source (TAMS) asset', () => {
    const tamsPlayback = {
      url: 'https://api/media/tams/a-9/sources/s',
      format: 'tams',
      source: { load: { timerange: '[100:0_3700:0)' }, originSeconds: 100 },
    };

    it('asks for TAMS and loads the source as TAMS, not as a file', () => {
      h.playback = tamsPlayback;
      renderPlayer();
      expect(h.playbackArgs[0]).toEqual(['a-9', undefined, { tams: true }]);
      const options = lastOptions();
      expect(options.tams).toEqual({ timerange: '[100:0_3700:0)' });
      expect(options.fileFormat).toBeUndefined();
      expect(options.frameRate).toBeUndefined();
      expect(options.url).toBe('https://api/media/tams/a-9/sources/s');
    });

    it('cues the span in player time, once the load reports its media start', () => {
      h.playback = tamsPlayback;
      h.tamsMediaStartTime = 90;
      h.state.isReady = true;
      renderPlayer();
      // 10 s into the asset = origin 100 - media start 90 = +10.
      expect(h.seek).toHaveBeenCalledWith(20);
    });

    it('does not cue before the media start is known', () => {
      h.playback = tamsPlayback;
      h.state.isReady = true;
      renderPlayer();
      expect(h.seek).not.toHaveBeenCalled();
    });

    it('shows the failed message when the resolve names nothing playable', () => {
      h.playback = { url: '', format: 'mpegts' };
      renderPlayer();
      expect(screen.getByTestId('entity-feature-player-error')).toBeInTheDocument();
    });
  });

  it('shows an error in the frame, and no controls, when playback cannot be resolved', () => {
    h.playbackError = true;
    renderPlayer();
    expect(screen.getByTestId('entity-feature-player-error')).toHaveTextContent(
      'VIEW_RENDERER.FEATURE_PLAYER_VIDEO_FAILED'
    );
    expect(screen.queryByTestId('control-bar')).toBeNull();
  });
});
