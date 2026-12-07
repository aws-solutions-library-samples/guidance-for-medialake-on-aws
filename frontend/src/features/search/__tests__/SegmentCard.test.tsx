/**
 * SegmentCard rendering — the moment card that replaced MomentResultCard.
 *
 * What is worth pinning here is not the layout but the claims the card makes:
 *
 *  1. a VIDEO moment reads as SMPTE at the asset's real rate, and an AUDIO moment
 *     reads as millisecond media time, because audio has no frames to number;
 *  2. the bottom action row acts on the OWNING ASSET, because that is the only
 *     thing "Details" or "download" can mean for a 4-second interval;
 *  3. a press while the preview is playing does not throw the page away.
 */

import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    // Interpolating in the mock keeps the assertions about the VALUES the card
    // computed rather than about key names.
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join('|')}` : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

/**
 * The Omakase player, mocked.
 *
 * The card mounts the REAL player through `useOmakasePlayer` (bounded to one live
 * engine by `useCardPlayerSlot`, exactly as the audio card does). These tests are
 * about what the CARD does — arm on press, swap poster for player, cue to the in
 * point, fall back on failure — so the library is stubbed and its own lifecycle is
 * covered by `shared/player/__tests__`.
 *
 * `player` is mutable so a test can make the instance not-ready or failed.
 */
const player = {
  isReady: true,
  error: undefined as Error | undefined,
  duration: 1432.598,
  playing: false,
  seek: vi.fn(),
  play: vi.fn(),
};

const timeStore = vi.hoisted(() => ({ current: null as unknown }));
vi.mock('@/shared/player', async () => {
  const { createPlayerTimeStore } = await import('@/shared/player/playerTimeStore');
  timeStore.current ??= createPlayerTimeStore();
  return {
    preloadOmakasePlayer: vi.fn(),
    useOmakasePlayer: () => ({
      timeStore: timeStore.current,
      containerRef: { current: null },
      isReady: player.isReady,
      error: player.error,
      state: { playing: player.playing, duration: player.duration, muted: false },
      controls: { seek: player.seek, play: player.play, pause: vi.fn() },
    }),
  };
});

import { CardConfigProvider, SegmentCard, type SegmentCardData } from '@/shared/components/cards';
import { toAssetSegmentRef } from '@/shared/components/cards/segmentRef';
// Deep import on purpose: the slot arbiter is a card-system internal (its reset
// helper is test-only) and is deliberately not on the public barrel.
import {
  cardPlayerIds,
  getActiveCardPlayerActions,
  __resetActiveCardPlayerForTests,
} from '@/shared/components/cards/media/activeCardPlayer';
import { Film } from 'lucide-react';
import { frameRateFromFps } from '@/shared/utils/timecode';

/** Minimal shape of a resolved card action, so the spy needs no real hook. */
type CardActionLike = {
  id: string;
  labelKey: string;
  icon: typeof Film;
  placement: 'primary' | 'inline' | 'overflow';
  onAction: (d: unknown) => void;
};

/**
 * 29.97 as the app resolves it: drop-frame, matching the deployed player's own
 * readout. The `;` in the expectations below is that, not a typo.
 */
const RATE_2997 = frameRateFromFps(29.97)!;

/**
 * A controllable IntersectionObserver, copied in intent from
 * `cards/media/__tests__/useCardPlayerSlot.test.tsx`.
 *
 * The global mock in `src/test/setup.ts` never fires its callback, so a card can
 * never become "in view" and `useCardPlayerSlot` never opens the gate — which
 * would make every playback assertion here silently unreachable rather than
 * failing honestly.
 */
type ObserverCallback = (entries: { isIntersecting: boolean }[]) => void;
let observerCallbacks: ObserverCallback[] = [];

class VisibleIntersectionObserver {
  constructor(cb: ObserverCallback) {
    observerCallbacks.push(cb);
  }
  observe() {
    // Report visible immediately: these tests are about what an ON-SCREEN card
    // does, and the scroll-away release is already covered by the slot's own tests.
    act(() => {
      for (const cb of observerCallbacks) cb([{ isIntersecting: true }]);
    });
  }
  unobserve() {}
  disconnect() {}
  takeRecords() {
    return [];
  }
}

beforeEach(() => {
  observerCallbacks = [];
  vi.stubGlobal('IntersectionObserver', VisibleIntersectionObserver);
  player.isReady = true;
  player.error = undefined;
  player.duration = 1432.598;
  player.playing = false;
  player.seek.mockClear();
  player.play.mockClear();
  // The slot arbiter is a module singleton, so one test's playing card would
  // otherwise suppress the next test's press.
  __resetActiveCardPlayerForTests();
});

afterEach(() => {
  vi.unstubAllGlobals();
  __resetActiveCardPlayerForTests();
});

beforeAll(() => {
  // jsdom implements no media pipeline, so `play()` is absent and calling it
  // throws "not implemented". The card treats a rejected play() as normal (an
  // autoplay policy said no) and keeps its controls, which is exactly the
  // behaviour a stub reproduces.
  Object.defineProperty(HTMLMediaElement.prototype, 'play', {
    configurable: true,
    value: vi.fn().mockRejectedValue(new Error('not allowed')),
  });
});

/** The corpus moment: "Our top story today…" at 16636–20516 ms. */
function segment(overrides: Partial<SegmentCardData> = {}): SegmentCardData {
  return {
    id: 'default:01a039da15ba:audio.speaker-turns:1:seg-1',
    assetId: '01a039da15ba_41c207b56b10',
    assetTitle: 'Markets082324.mp4',
    assetType: 'video',
    text: 'Our top story today is stocks are rallying and bond yields tumbling.',
    startMs: 16_636,
    endMs: 20_516,
    namespace: 'audio.speaker-turns',
    speaker: 'SPEAKER_02',
    confidence: 0.975,
    ...overrides,
  };
}

function renderCard(props: Partial<React.ComponentProps<typeof SegmentCard>> = {}) {
  return render(
    <CardConfigProvider screenContext="search" orientation="vertical">
      <SegmentCard data={segment()} {...props} />
    </CardConfigProvider>
  );
}

describe('SegmentCard time formatting', () => {
  it('shows SMPTE in and out points for a video moment', () => {
    renderCard({ frameRate: RATE_2997 });
    // One chip naming the whole moment, in → out.
    expect(screen.getByText('00:00:16;18 → 00:00:20;14')).toBeInTheDocument();
  });

  it('falls back to millisecond media time with no frame rate', () => {
    // The audio case, and the unprobed-video case. Never a guessed rate.
    renderCard();
    expect(screen.getByText('00:00:16.636 → 00:00:20.516')).toBeInTheDocument();
  });

  it('puts the timecode in the accessible name, ahead of the text', () => {
    renderCard({ frameRate: RATE_2997 });
    // A screen-reader user scanning a blended grid needs to know this is a moment
    // before they hear the transcript line.
    expect(
      screen.getByRole('article', { name: /00:00:16;18 – 00:00:20;14\|Markets082324\.mp4/ })
    ).toBeInTheDocument();
  });
});

describe('SegmentCard poster honesty', () => {
  it('no longer prints a "frame <tc>" caveat under the text', () => {
    // Removed deliberately. Cues are 1 s apart, so on a one-cue-per-second
    // filmstrip this fired on very nearly every card — it read as boilerplate
    // rather than as the caveat it was, and it pushed the action bar further from
    // the image. The in/out points over the frame are the timing a reader acts on.
    renderCard({ frameRate: RATE_2997, posterUrl: 'frame.jpg' });
    expect(screen.queryByText(/RESULTS\.FRAME_AT/)).not.toBeInTheDocument();
  });

  it('renders the poster as decorative, not as content', () => {
    // The accessible name already carries the timecode and the asset; "frame at
    // 00:00:17:00" as alt text adds nothing actionable.
    const { container } = renderCard({ posterUrl: 'frame.jpg', frameRate: RATE_2997 });
    const img = container.querySelector('img[src="frame.jpg"]');
    expect(img).toBeTruthy();
    expect(img).toHaveAttribute('aria-hidden', 'true');
    expect(img).toHaveAttribute('alt', '');
  });
});

describe('SegmentCard inline playback', () => {
  it('offers play on the asset KIND, before any proxy is resolved', () => {
    // The button's presence must NOT wait on a resolved URL: resolving up front
    // for every card is exactly the per-row fan-out the lazy path avoids.
    renderCard({ frameRate: RATE_2997, posterUrl: 'frame.jpg', canPlay: true });
    expect(screen.getByRole('button', { name: /RESULTS\.PLAY_FROM/ })).toBeInTheDocument();
  });

  it('offers no play affordance for an asset that cannot be played', () => {
    renderCard({ frameRate: RATE_2997, posterUrl: 'frame.jpg' });
    expect(screen.queryByRole('button', { name: /RESULTS\.PLAY_FROM/ })).not.toBeInTheDocument();
  });

  it('asks the container to resolve the proxy on press, not on render', async () => {
    const onRequestPlay = vi.fn();
    renderCard({ frameRate: RATE_2997, posterUrl: 'frame.jpg', canPlay: true, onRequestPlay });
    expect(onRequestPlay).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: /RESULTS\.PLAY_FROM/ }));
    expect(onRequestPlay).toHaveBeenCalledTimes(1);
  });

  it('keeps the poster up while the proxy is still resolving', async () => {
    // Armed but urlless. A <video> with no src is a black box that reads as a
    // broken player, so the frame stays until there is something to play.
    const { container } = renderCard({
      frameRate: RATE_2997,
      posterUrl: 'frame.jpg',
      canPlay: true,
    });
    await userEvent.click(screen.getByRole('button', { name: /RESULTS\.PLAY_FROM/ }));
    expect(container.querySelector('video')).toBeNull();
    expect(container.querySelector('img[src="frame.jpg"]')).toBeTruthy();
  });

  it('names the in point in the play label, so the button says where it starts', () => {
    renderCard({
      frameRate: RATE_2997,
      posterUrl: 'frame.jpg',
      canPlay: true,
      mediaUrl: '/media/proxy/a.mp4',
    });
    expect(
      screen.getByRole('button', { name: 'RESULTS.PLAY_FROM:00:00:16;18' })
    ).toBeInTheDocument();
  });

  it('shows the frame, not a player, until asked', () => {
    // "Show the thumbnail frame immediately" — the poster is the default state and
    // no decode pipeline is armed by merely rendering the card.
    const { container } = renderCard({
      frameRate: RATE_2997,
      posterUrl: 'frame.jpg',
      canPlay: true,
      mediaUrl: '/media/proxy/a.mp4',
    });
    expect(container.querySelector('img[src="frame.jpg"]')).toBeTruthy();
    expect(container.querySelector('video')).toBeNull();
  });

  it('mounts the player and cues it to the in point once played', async () => {
    renderCard({
      frameRate: RATE_2997,
      posterUrl: 'frame.jpg',
      canPlay: true,
      mediaUrl: '/media/proxy/a.mp4',
    });

    await userEvent.click(screen.getByRole('button', { name: /RESULTS\.PLAY_FROM/ }));

    // The seek IS the preview: the proxy is the whole asset, so without it the
    // card would play the file's opening shot instead of this moment.
    expect(player.seek).toHaveBeenCalledWith(16.636);
    // Played once the cue has settled. This mock has no media element to confirm the
    // seek, so the cue reveals after its bounded retries (6 x 300 ms) and then plays.
    await vi.waitFor(() => expect(player.play).toHaveBeenCalled(), { timeout: 3000 });
  });

  it('does not cue until the player reports ready', async () => {
    // Seeking a player that has not initialized is discarded, which is how a
    // moment link silently starts at zero.
    player.isReady = false;
    renderCard({
      frameRate: RATE_2997,
      posterUrl: 'frame.jpg',
      canPlay: true,
      mediaUrl: '/media/proxy/a.mp4',
    });
    await userEvent.click(screen.getByRole('button', { name: /RESULTS\.PLAY_FROM/ }));
    expect(player.seek).not.toHaveBeenCalled();
  });

  it('clamps a cue that would land past the end of a shorter proxy', async () => {
    // A proxy can be shorter than the source; seeking past its end would sit on
    // nothing rather than playing.
    player.duration = 100;
    render(
      <CardConfigProvider screenContext="search" orientation="vertical">
        <SegmentCard
          data={segment({ startMs: 5_000_000 })}
          frameRate={RATE_2997}
          canPlay
          mediaUrl="/media/proxy/a.mp4"
        />
      </CardConfigProvider>
    );
    await userEvent.click(screen.getByRole('button', { name: /RESULTS\.PLAY_FROM/ }));
    expect(player.seek).toHaveBeenCalledWith(99.9);
  });

  it('falls back to the poster for good when the media will not play', async () => {
    player.error = new Error('decode failed');
    const { container } = renderCard({
      frameRate: RATE_2997,
      posterUrl: 'frame.jpg',
      canPlay: true,
      mediaUrl: '/media/proxy/broken.mp4',
    });
    await userEvent.click(screen.getByRole('button', { name: /RESULTS\.PLAY_FROM/ }));

    // Frame back, and no play button — re-arming would walk into the same failure
    // on every hover.
    expect(container.querySelector('img[src="frame.jpg"]')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /RESULTS\.PLAY_FROM/ })).not.toBeInTheDocument();
  });

  it('does not open the asset when the play button is pressed', async () => {
    // The card's press opens the asset page. Pressing play must not do both.
    const onPress = vi.fn();
    render(
      <CardConfigProvider screenContext="search" orientation="vertical">
        <SegmentCard
          data={segment()}
          frameRate={RATE_2997}
          posterUrl="frame.jpg"
          canPlay
          mediaUrl="/media/proxy/a.mp4"
          onPress={onPress}
        />
      </CardConfigProvider>
    );
    await userEvent.click(screen.getByRole('button', { name: /RESULTS\.PLAY_FROM/ }));
    expect(onPress).not.toHaveBeenCalled();
  });

  it('hides the timecode overlay while the player owns the media area', async () => {
    // The native controls occupy the bottom edge; two time readouts stacked there
    // is worse than either alone.
    renderCard({
      frameRate: RATE_2997,
      posterUrl: 'frame.jpg',
      canPlay: true,
      mediaUrl: '/media/proxy/a.mp4',
    });
    expect(screen.getByText('00:00:16;18 → 00:00:20;14')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /RESULTS\.PLAY_FROM/ }));
    expect(screen.queryByText('00:00:16;18 → 00:00:20;14')).not.toBeInTheDocument();
  });
});

describe('SegmentCard lane and speaker', () => {
  it('humanizes the governed namespace', () => {
    renderCard({ frameRate: RATE_2997 });
    expect(screen.getByText('Speaker turns')).toBeInTheDocument();
  });

  it('prefers the contributing lanes over the single namespace when merged', () => {
    render(
      <CardConfigProvider screenContext="search" orientation="vertical">
        <SegmentCard
          data={segment({
            merged: true,
            contributorCount: 3,
            contributingNamespaces: ['audio.transcript', 'appearances.people'],
          })}
          frameRate={RATE_2997}
        />
      </CardConfigProvider>
    );
    expect(screen.getByText('Transcript')).toBeInTheDocument();
    expect(screen.getByText('People')).toBeInTheDocument();
    expect(screen.getByText('RESULTS.MERGED_MOMENT:3')).toBeInTheDocument();
  });

  it('shows confidence as a whole percent', () => {
    // "0.975" reads as precision the model does not have.
    renderCard({ frameRate: RATE_2997 });
    expect(screen.getByText('98%')).toBeInTheDocument();
  });
});

describe('SegmentCard bottom action row', () => {
  /** A stand-in for `useAssetCardActions().getSegmentActions`, capturing its subject. */
  function actionSpy() {
    const seen: Array<{ id: string; assetId: string; startMs?: number; endMs?: number }> = [];
    const onAction = vi.fn();
    const getSegmentActions = (d: {
      id: string;
      assetId: string;
      startMs?: number;
      endMs?: number;
    }): CardActionLike[] => {
      seen.push({ id: d.id, assetId: d.assetId, startMs: d.startMs, endMs: d.endMs });
      return [
        { id: 'open', labelKey: 'CARD_ACTIONS.OPEN', icon: Film, placement: 'primary', onAction },
        {
          id: 'openAsset',
          labelKey: 'CARD_ACTIONS.OPEN_ASSET',
          icon: Film,
          placement: 'inline',
          onAction,
        },
      ];
    };
    return { seen, onAction, getSegmentActions };
  }

  it('renders the row, including the primary Details button', () => {
    const { getSegmentActions } = actionSpy();
    renderCard({ frameRate: RATE_2997, getSegmentActions: getSegmentActions as never });

    // The primary action renders as a LABELLED button, which is what makes it the
    // discoverable route into the asset rather than one more anonymous icon.
    expect(screen.getByRole('button', { name: /CARD_ACTIONS\.OPEN$/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /CARD_ACTIONS\.OPEN_ASSET/ })).toBeInTheDocument();
  });

  it('asks for actions against the MOMENT itself, so they resolve to its asset-segment ref', () => {
    // The card used to synthesise its owning asset as the action
    // subject, so "add to bin" on a moment added the 55-minute parent. Now the action
    // factory receives the moment's own data, and the ref it builds names the asset AND
    // the interval — the identity every other surface dedupes and stores by.
    const { seen, getSegmentActions } = actionSpy();
    renderCard({ frameRate: RATE_2997, getSegmentActions: getSegmentActions as never });

    const subject = seen[0];
    expect(subject.id).toBe(segment().id);
    expect(subject.assetId).toBe(segment().assetId);
    const ref = toAssetSegmentRef(segment());
    expect(ref?.ref.kind).toBe('asset_segment');
    expect(ref?.ref.assetId).toBe(segment().assetId);
    expect(ref?.refKey.startsWith(`ASEG#${segment().assetId}#T#`)).toBe(true);
  });

  it('renders no row at all when the caller wires no actions', () => {
    // Embedded surfaces (stories, dashboards) have no mutation wiring, and an empty
    // bar would still take vertical space in a fixed-estimate grid.
    renderCard({ frameRate: RATE_2997 });
    expect(screen.queryByRole('button', { name: /CARD_ACTIONS\./ })).not.toBeInTheDocument();
  });
});

describe('SegmentCard press while playing', () => {
  it('does not open the asset once the preview is playing', async () => {
    const onPress = vi.fn();
    renderCard({ frameRate: RATE_2997, onPress });
    act(() => {
      getActiveCardPlayerActions().pin(cardPlayerIds.segment(segment().id));
    });

    await userEvent.click(screen.getByTestId('segment-result-card'));

    expect(onPress).not.toHaveBeenCalled();
  });

  it('opens the asset normally when nothing is playing', async () => {
    const onPress = vi.fn();
    renderCard({ frameRate: RATE_2997, onPress });

    await userEvent.click(screen.getByTestId('segment-result-card'));

    expect(onPress).toHaveBeenCalledTimes(1);
  });
});

describe('SegmentCard asset fields', () => {
  const asset = {
    id: '01a039da15ba_41c207b56b10',
    filename: 'Markets082324.mp4',
    fileType: 'video',
    type: 'video' as const,
    dateCreated: 'Oct 23, 2026',
    dateModified: '',
    fileSize: '9.38 GB',
    dimensions: '1920 × 1080',
    tags: [],
  };

  it("shows the owning asset's selected fields when the search attached them", () => {
    renderCard({ data: segment({ asset }) });
    expect(screen.getByText('9.38 GB')).toBeInTheDocument();
    expect(screen.getByText('1920 × 1080')).toBeInTheDocument();
    expect(screen.getByText('Oct 23, 2026')).toBeInTheDocument();
  });

  it('renders no field rows without the owning asset facts', () => {
    renderCard();
    expect(screen.queryByText('9.38 GB')).not.toBeInTheDocument();
    expect(document.querySelector('[data-slot="card-metadata"]')).toBeNull();
  });
});
