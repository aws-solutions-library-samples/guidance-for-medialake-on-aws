/**
 * The DEFAULT theme's in-player bar as `useOmakasePlayer` configures it.
 *
 *   - `controlBar` names real `DefaultThemeControl` members (FULLSCREEN_TOGGLE — the
 *     library has no FULLSCREEN), plus the transport row when `skipSeconds` is set.
 *   - `skipSeconds` turns the theme's ten-frame buttons into N-second skips.
 *   - `keyboardShortcuts` builds one hidden shortcut-only ControlBar per player and
 *     destroys it before the player goes; off by default. The card chroming (`stamp`)
 *     gets the same focus-scoped shortcuts as the embedded player.
 */
import { fireEvent, render, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const h = vi.hoisted(() => ({
  configs: [] as Record<string, unknown>[],
  bars: [] as { config: Record<string, unknown>; destroyed: number }[],
  destroyed: 0,
  skip: new Map<string, HTMLElement>(),
}));

vi.mock('@byomakase/omakase-player', () => {
  const settled = () => ({
    subscribe(handlers: { next?: (v: unknown) => void } = {}) {
      handlers.next?.(undefined);
      return { unsubscribe() {} };
    },
  });
  class FakePlayer {
    player = {
      onEvent$: { subscribe: () => ({ unsubscribe() {} }) },
      play: settled,
      pause: settled,
      seekTo: settled,
      seekFromCurrentTime: settled,
      setPlaybackRate: settled,
      toggleFullScreen: settled,
      isFullScreen: () => false,
      getCurrentTime: () => 0,
      getDuration: () => 0,
      unloadMainMedia: settled,
      removeAllSidecarTracks: settled,
      isMainMediaLoaded: false,
      audio: {
        onEvent$: { subscribe: () => ({ unsubscribe() {} }) },
        volume: 1,
        muted: false,
        setVolume: settled,
        setMuted: settled,
        toggleMuted: settled,
      },
    };
    chroming = {
      setThemeConfig: settled,
      setWatermark: settled,
      setFloatingTimeVisible: settled,
      setThumbnailTrack: settled,
      getPlayerChromingElement: (selector: string) => h.skip.get(selector),
    };
    constructor(config: Record<string, unknown>) {
      h.configs.push(config);
    }
    loadMainMedia() {
      return { subscribe: () => ({ unsubscribe() {} }) };
    }
    destroy() {
      h.destroyed += 1;
    }
  }
  class FakeControlBar {
    record: { config: Record<string, unknown>; destroyed: number };
    constructor(config: Record<string, unknown>) {
      this.record = { config, destroyed: 0 };
      h.bars.push(this.record);
    }
    destroy() {
      this.record.destroyed += 1;
    }
  }
  const anyEnum: unknown = new Proxy(
    {},
    { get: (_t, key) => (typeof key === 'string' ? key : undefined) }
  );
  const exports: Record<string, unknown> = {
    OmakasePlayer: FakePlayer,
    ControlBar: FakeControlBar,
    // A real enum: a member the library lacks reads as undefined, as in the library.
    DefaultThemeControl: {
      PLAY: 'PLAY',
      FRAME_FORWARD: 'FRAME_FORWARD',
      TEN_FRAMES_FORWARD: 'TEN_FRAMES_FORWARD',
      FRAME_BACKWARD: 'FRAME_BACKWARD',
      TEN_FRAMES_BACKWARD: 'TEN_FRAMES_BACKWARD',
      TIME_TOGGLE: 'TIME_TOGGLE',
      FULLSCREEN_TOGGLE: 'FULLSCREEN_TOGGLE',
      TEXT_TOGGLE: 'TEXT_TOGGLE',
      VOLUME: 'VOLUME',
      SCRUBBER: 'SCRUBBER',
      PLAYBACK_RATE: 'PLAYBACK_RATE',
    },
  };
  return new Proxy(exports, {
    get: (target, key) => (key in target ? target[key as string] : anyEnum),
    has: () => true,
  });
});
vi.mock('@byomakase/omakase-player/dist/omakase-player.css', () => ({}));
vi.mock('@/shared/api/mediaSession', () => ({
  isSignedMediaSrc: (src: string) => src.startsWith('/media/'),
  whenMediaSessionReady: () => Promise.resolve(),
}));

const { useOmakasePlayer } = await import('../useOmakasePlayer');
const { TEN_FRAME_BUTTON_SELECTORS } = await import('../inPlayerControls');

function Harness(props: { skipSeconds?: number; keyboardShortcuts?: boolean }) {
  const { containerRef } = useOmakasePlayer({
    url: 'https://cdn/a.mp4',
    playerId: 'p1',
    theme: 'default',
    themeConfig: { controlBarVisibility: 'enabled', skipSeconds: props.skipSeconds },
    keyboardShortcuts: props.keyboardShortcuts,
  });
  return <div id="p1" ref={containerRef} />;
}

/** The card player's configuration: stamp chroming, shortcuts while it is in use. */
function StampHarness() {
  const { containerRef } = useOmakasePlayer({
    url: 'https://cdn/a.mp4',
    playerId: 'p2',
    theme: 'stamp',
    keyboardShortcuts: 'focus',
  });
  return (
    <>
      <div id="p2" data-testid="stamp-player" ref={containerRef} />
      <button type="button">outside</button>
    </>
  );
}

const controlBarOf = () =>
  (h.configs[0]?.chromingThemeConfig as { controlBar: unknown[] } | undefined)?.controlBar;

beforeEach(() => {
  h.configs.length = 0;
  h.bars.length = 0;
  h.destroyed = 0;
  h.skip.clear();
  for (const selector of Object.values(TEN_FRAME_BUTTON_SELECTORS)) {
    h.skip.set(selector, document.createElement('omakase-time-skip-button'));
  }
});

describe('the in-player control bar', () => {
  it('names only real controls, so the fullscreen button is shown', async () => {
    render(<Harness />);
    await waitFor(() => expect(controlBarOf()).toBeDefined());
    expect(controlBarOf()).not.toContain(undefined);
    expect(controlBarOf()).toContain('FULLSCREEN_TOGGLE');
    expect(controlBarOf()).not.toContain('TEN_FRAMES_FORWARD');
  });

  it('with skipSeconds, shows the transport row and retargets the outer pair', async () => {
    render(<Harness skipSeconds={10} />);
    await waitFor(() => expect(controlBarOf()).toBeDefined());
    expect(controlBarOf()).toEqual(
      expect.arrayContaining([
        'FRAME_BACKWARD',
        'FRAME_FORWARD',
        'TEN_FRAMES_BACKWARD',
        'TEN_FRAMES_FORWARD',
      ])
    );
    const fwd = h.skip.get(TEN_FRAME_BUTTON_SELECTORS.forward)!;
    const back = h.skip.get(TEN_FRAME_BUTTON_SELECTORS.backward)!;
    await waitFor(() => expect(fwd.getAttribute('amount')).toBe('10'));
    expect(fwd.getAttribute('unit')).toBe('second');
    expect(back.getAttribute('amount')).toBe('-10');
  });
});

describe('keyboard shortcuts', () => {
  it('are off by default', async () => {
    render(<Harness />);
    await waitFor(() => expect(h.configs).toHaveLength(1));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(h.bars).toHaveLength(0);
  });

  it('build one hidden shortcut bar, destroyed before the player on unmount', async () => {
    const view = render(<Harness keyboardShortcuts />);
    await waitFor(() => expect(h.bars).toHaveLength(1));
    expect(h.bars[0].config).toMatchObject({ keyboardShortcutsEnabled: true, theme: 'DEFAULT' });
    const container = document.getElementById(h.bars[0].config.controlBarHTMLElementId as string)!;
    expect(container.hidden).toBe(true);

    view.unmount();
    expect(h.bars[0].destroyed).toBe(1);
    expect(h.destroyed).toBe(1);
    expect(document.getElementById(h.bars[0].config.controlBarHTMLElementId as string)).toBeNull();
  });

  it('on the stamp card chroming, bind on focus inside and release on a press outside', async () => {
    const view = render(<StampHarness />);
    const player = view.getByTestId('stamp-player');
    await waitFor(() => expect(h.configs).toHaveLength(1));

    // Nothing is bound until the viewer works in this player.
    expect(h.bars).toHaveLength(0);
    await waitFor(() => {
      fireEvent.focusIn(player);
      expect(h.bars).toHaveLength(1);
    });
    expect(h.bars[0].config).toMatchObject({ keyboardShortcutsEnabled: true });
    expect(h.bars[0].destroyed).toBe(0);

    fireEvent.pointerDown(view.getByRole('button', { name: 'outside' }));
    expect(h.bars[0].destroyed).toBe(1);

    view.unmount();
  });
});
