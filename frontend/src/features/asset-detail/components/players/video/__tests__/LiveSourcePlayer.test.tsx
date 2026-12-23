/**
 * The live-source player against mocked asset reads and resolves:
 * - it plays the resolved TAMS source as TAMS, with the descriptor's load;
 * - it shows where the media stands, stepping aside for Omakase's own LIVE button while
 *   the source is live and the player is up;
 * - when the polled asset turns complete it re-resolves and reloads its range
 *   (on demand), and stops polling;
 * - on a real clock it says when the frame under the playhead was recorded;
 * - it shows the hour's filmstrip as the scrub track, shifted into player time when
 *   the load began after the timeline's start.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { Asset, MediaTimeline } from '../../../../types';
import type { PlayerTimeStore } from '@/shared/player';
import { setPreferredTimeZone } from '@/shared/utils/timeZone';

const get = vi.fn();
const post = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    getApiBaseUrl: () => '/v1',
    getApiAccessToken: async () => 'viewer-token',
    api: {
      ...actual.api,
      get: (...args: unknown[]) => get(...args),
      post: (...args: unknown[]) => post(...args),
    },
  };
});

vi.mock('@/shared/api/mediaSession', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  whenMediaSessionReady: async () => {},
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    // The recorded instant is the one value worth reading back.
    t: (key: string, options?: { time?: string }) =>
      key === 'LIVE_SOURCE.RECORDED_AT' ? `${key} ${options?.time}` : key,
  }),
}));

const playerOptions: Array<Record<string, unknown>> = [];
const playerState: {
  isReady: boolean;
  duration: number;
  tamsMediaStartTime: number | null;
} = { isReady: true, duration: 0, tamsMediaStartTime: null };
const { seek } = vi.hoisted(() => ({ seek: vi.fn() }));
const controls = { seek };
vi.mock('@/shared/player', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  useOmakasePlayer: (options: Record<string, unknown>) => {
    playerOptions.push(options);
    return {
      containerRef: { current: null },
      controls,
      isReady: playerState.isReady && Boolean(options.url),
      isLoading: false,
      error: null,
      state: { duration: playerState.duration },
      tamsMediaStartTime: playerState.tamsMediaStartTime,
    };
  },
}));

import { LiveSourcePlayer } from '../LiveSourcePlayer';
import {
  LIVE_SOURCE_FALLBACK_POLL_MS,
  STALLED_SOURCE_FALLBACK_POLL_MS,
} from '../../../../utils/liveSource';

const ORIGIN = window.location.origin;
const SOURCE_URL = 'media/tams/asset-1/sources/0b6b3d2e-0000-4000-8000-00000000000a';
const RANGE = '[1761200000:0_1761203600:0)';
/** What the player was last asked to load: its URL and its TAMS load. */
const LIVE_MANIFEST = `${SOURCE_URL}|{"duration":3600}`;
const RANGE_MANIFEST = `${SOURCE_URL}|{"timerange":"${RANGE}"}`;

const timeline = (liveness: MediaTimeline['liveness']): MediaTimeline => ({
  start: '1761200000000000000',
  head: '1761203600000000000',
  end: liveness === 'complete' ? '1761203600000000000' : null,
  headUpdatedAt: '2026-10-23T10:00:00Z',
  segmentDuration: 6,
  liveness,
});

/** The asset detail as `GET /assets/{id}` serves it (raw, before transform). */
const rawAsset = (liveness: MediaTimeline['liveness']) => ({
  data: {
    assetId: 'asset-1',
    tenantId: 't-1',
    inventoryId: 'inv-1',
    title: 'Studio A',
    assetType: 'video',
    status: 'active',
    version: 1,
    fileSize: null,
    createdAt: '2026-10-23T09:00:00Z',
    updatedAt: '2026-10-23T10:00:00Z',
    createdBy: '',
    connectorId: 'conn-1',
    sourceRef: '0b6b3d2e-0000-4000-8000-00000000000a',
    mediaTimeline: timeline(liveness),
  },
});

const asset = (liveness: MediaTimeline['liveness']) =>
  ({
    assetId: 'asset-1',
    name: 'Studio A',
    type: 'video',
    status: 'active',
    size: 0,
    connectorId: 'conn-1',
    sourceRef: '0b6b3d2e-0000-4000-8000-00000000000a',
    mediaTimeline: timeline(liveness),
  }) as unknown as Asset;

function resolveWith(live: boolean, extra: Record<string, unknown> = {}) {
  return {
    data: {
      representationId: 'rep-src',
      components: [],
      playback: {
        kind: 'tams',
        live,
        url: SOURCE_URL,
        origin: '1761200000:0',
        ...(live ? { windowSeconds: 3600 } : { timerange: RANGE }),
        ...extra,
      },
    },
  };
}

function renderWithClient(initial: Asset) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = (a: Asset) => (
    <QueryClientProvider client={client}>
      <LiveSourcePlayer asset={a} />
    </QueryClientProvider>
  );
  const result = render(tree(initial));
  return { client, rerender: (a: Asset) => result.rerender(tree(a)) };
}

function renderPlayer(initial: Asset) {
  return renderWithClient(initial).client;
}

const lastOptions = (): Record<string, unknown> & { url: string } => {
  const options = playerOptions[playerOptions.length - 1]!;
  const url = String(options.url ?? '');
  return {
    ...options,
    // `${absolute url}|${load}` against the API base, so one string says what plays.
    url: url ? `${url}|${JSON.stringify(options.tams)}` : '',
  };
};
const FILMSTRIP = 'still/filmstrip';
const isFilmstripResolve = (body: unknown) =>
  (body as { accepts?: string[] } | undefined)?.accepts?.[0] === FILMSTRIP;
/** The playback resolves, not the filmstrip's. */
const resolves = () =>
  post.mock.calls.filter(
    ([url, body]) => url === 'assets/asset-1/resolve' && !isFilmstripResolve(body)
  );
const filmstripResolves = () =>
  post.mock.calls.filter(
    ([url, body]) => url === 'assets/asset-1/resolve' && isFilmstripResolve(body)
  );

/** The hour's filmstrip VTT, as the managed plane serves it. */
const VTT_URL = `${ORIGIN}/media/thumb/tenant/t-1/assets/asset-1/representations/rep-fs/thumbnails-0123456789abcdef.vtt`;
const FRAMES = `${ORIGIN}/media/thumb/tenant/t-1/assets/asset-1/representations/rep-fs/scrub`;
const STORED_VTT = [
  'WEBVTT',
  '',
  '00:09:58.000 --> 00:10:00.000',
  'scrub/00598000.jpg',
  '',
  '00:10:00.000 --> 00:10:02.000',
  'scrub/00600000.jpg',
  '',
].join('\n');
const filmstripResolve = () => ({
  data: {
    representationId: 'rep-fs',
    primaryComponentId: 'index',
    components: [{ componentId: 'index', format: 'vtt', location: { signedUrl: VTT_URL } }],
  },
});
/** Whether the next filmstrip resolve finds one (most hours have none). */
let hasFilmstrip = false;
const assetReads = () => get.mock.calls.filter(([url]) => url === 'assets/asset-1');

/** Where the source stands on the server: what the next read and resolve answer. */
let current: MediaTimeline['liveness'] = 'live';
const setLiveness = (liveness: MediaTimeline['liveness']) => {
  current = liveness;
};

beforeEach(() => {
  playerOptions.length = 0;
  playerState.isReady = true;
  playerState.duration = 0;
  playerState.tamsMediaStartTime = null;
  seek.mockReset();
  current = 'live';
  get.mockImplementation(async (url: string) => {
    if (url === 'assets/asset-1') return rawAsset(current);
    throw new Error(`unexpected GET ${url}`);
  });
  hasFilmstrip = false;
  post.mockImplementation(async (_url: string, body: unknown) => {
    if (isFilmstripResolve(body)) {
      if (hasFilmstrip) return filmstripResolve();
      throw new Error('404 REPRESENTATION_UNAVAILABLE');
    }
    return resolveWith(current !== 'complete');
  });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  get.mockReset();
  post.mockReset();
});

describe('LiveSourcePlayer', () => {
  it('plays the source as TAMS, a sliding live hour, resolved against the API base', async () => {
    renderPlayer(asset('live'));

    await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));
    expect(post).toHaveBeenCalledWith('assets/asset-1/resolve', {
      accepts: ['proxy/viewing', 'source/original'],
    });
    const options = lastOptions();
    expect(options.tams).toEqual({ duration: 3600 });
    // Nothing that assumes a fixed-length file, and no file format to hint.
    expect(options.fileFormat).toBeUndefined();
    expect(options.frameRate).toBeUndefined();
    expect(options.thumbnailVttUrl).toBeUndefined();
  });

  it("counts elapsed time, not a frame timecode from the store's raw stamp", async () => {
    renderPlayer(asset('live'));
    await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));

    expect(lastOptions().themeConfig).toMatchObject({ timeDisplay: 'elapsed' });
  });

  it("leaves Live to Omakase's own LIVE button once the live stream is up", async () => {
    playerState.isReady = false;
    const { rerender } = renderWithClient(asset('live'));
    // Before the player is up, nothing else says the source is live.
    expect(screen.getByTestId('liveness-badge')).toHaveAttribute('data-liveness', 'live');

    playerState.isReady = true;
    rerender(asset('live'));
    await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));
    await waitFor(() => expect(screen.queryByTestId('liveness-badge')).toBeNull());
  });

  it('shows Stalled while the head has stopped, still on the live load', async () => {
    setLiveness('stalled');
    renderPlayer(asset('stalled'));

    await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));
    // Omakase cannot tell stalled from live, so this badge stays.
    expect(screen.getByTestId('liveness-badge')).toHaveAttribute('data-liveness', 'stalled');
  });

  it('re-reads a live source every 60 s and a stalled one every 5 minutes', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderPlayer(asset('live'));
    await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));
    const afterMount = assetReads().length;
    // Faster than the old 15 s poll would have: nothing.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LIVE_SOURCE_FALLBACK_POLL_MS / 2);
    });
    expect(assetReads()).toHaveLength(afterMount);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LIVE_SOURCE_FALLBACK_POLL_MS / 2 + 50);
    });
    await waitFor(() => expect(assetReads().length).toBe(afterMount + 1));

    // The read says stalled: the next read waits five minutes.
    setLiveness('stalled');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LIVE_SOURCE_FALLBACK_POLL_MS);
    });
    await waitFor(() => expect(assetReads().length).toBe(afterMount + 2));
    const stalledAt = assetReads().length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LIVE_SOURCE_FALLBACK_POLL_MS * 3);
    });
    expect(assetReads()).toHaveLength(stalledAt);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(
        STALLED_SOURCE_FALLBACK_POLL_MS - LIVE_SOURCE_FALLBACK_POLL_MS * 3 + 50
      );
    });
    await waitFor(() => expect(assetReads().length).toBe(stalledAt + 1));
  });

  it('re-resolves and reloads the range once the source is complete', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderPlayer(asset('live'));
    await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));
    expect(resolves()).toHaveLength(1);

    // The next poll reads the asset complete.
    setLiveness('complete');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LIVE_SOURCE_FALLBACK_POLL_MS);
    });

    await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${RANGE_MANIFEST}`));
    expect(resolves()).toHaveLength(2);
    // Complete is how every asset is assumed to be: nothing marks it.
    expect(screen.queryByTestId('liveness-badge')).toBeNull();
    expect(screen.getByTestId('live-source-player')).toHaveAttribute('data-phase', 'complete');

    // Complete: no more polling.
    const readsAtComplete = assetReads().length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LIVE_SOURCE_FALLBACK_POLL_MS * 3);
    });
    expect(assetReads()).toHaveLength(readsAtComplete);
  });

  it('re-reads the segment plane when the head moves, and not when it stands', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let head = '1761203600000000000';
    get.mockImplementation(async (url: string) => {
      if (url === 'assets/asset-1') {
        const raw = rawAsset('live');
        raw.data.mediaTimeline = { ...raw.data.mediaTimeline, head };
        return raw;
      }
      throw new Error(`unexpected GET ${url}`);
    });
    const client = renderPlayer(asset('live'));
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));
    const segmentPlane = () =>
      invalidate.mock.calls.filter(([filters]) =>
        JSON.stringify(filters?.queryKey).includes('"segments"')
      );
    expect(segmentPlane()).toHaveLength(0);

    // A poll that reads the same head re-reads no lane.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LIVE_SOURCE_FALLBACK_POLL_MS);
    });
    await waitFor(() => expect(assetReads().length).toBeGreaterThanOrEqual(2));
    expect(segmentPlane()).toHaveLength(0);

    // The head moved: the lanes are re-read once.
    head = '1761203660000000000';
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LIVE_SOURCE_FALLBACK_POLL_MS);
    });
    await waitFor(() => expect(segmentPlane()).toHaveLength(1));
    expect(segmentPlane()[0]![0]!.queryKey).toEqual(['assets', 'detail', 'asset-1', 'segments']);
  });

  it('keeps the live load playing while the range resolves', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderPlayer(asset('live'));
    await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));

    let answer: (value: unknown) => void = () => {};
    post.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
    setLiveness('complete');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LIVE_SOURCE_FALLBACK_POLL_MS);
    });
    await waitFor(() => expect(resolves()).toHaveLength(2));
    // Never dropped to an empty source in between.
    const urls = playerOptions.map((o) => (o.url ? `${o.url}|${JSON.stringify(o.tams)}` : ''));
    expect(urls.slice(urls.indexOf(`${ORIGIN}/v1/${LIVE_MANIFEST}`))).not.toContain('');
    expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`);

    await act(async () => {
      answer(resolveWith(false));
    });
    await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${RANGE_MANIFEST}`));
  });

  it('plays the range straight away for a complete asset, without polling', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    setLiveness('complete');
    renderPlayer(asset('complete'));

    await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${RANGE_MANIFEST}`));
    const reads = assetReads().length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(LIVE_SOURCE_FALLBACK_POLL_MS * 2);
    });
    expect(assetReads()).toHaveLength(reads);
  });

  describe('once the store has deleted the oldest media', () => {
    // The store holds media from 10 minutes after start; the live hour loaded from start.
    const AVAILABLE_FROM = '1761200600000000000';
    const withAvailableFrom = () => {
      get.mockImplementation(async (url: string) => {
        if (url === 'assets/asset-1') {
          const raw = rawAsset('live');
          raw.data.mediaTimeline = { ...raw.data.mediaTimeline, availableFrom: AVAILABLE_FROM };
          return raw;
        }
        throw new Error(`unexpected GET ${url}`);
      });
      const a = asset('live');
      a.mediaTimeline = { ...a.mediaTimeline!, availableFrom: AVAILABLE_FROM };
      return a;
    };
    const events = () =>
      lastOptions().events as { onSeek: (t: number) => void; onTimeUpdate: (t: number) => void };

    it('shades the part of the loaded range it no longer holds, with a hint', async () => {
      playerState.duration = 3600;
      playerState.tamsMediaStartTime = 1761200000;
      renderPlayer(withAvailableFrom());

      const shaded = await screen.findByTestId('live-source-unavailable-range');
      expect(shaded.style.width).toBe(`${(600 / 3600) * 100}%`);
      expect(shaded).toHaveAttribute('title', 'LIVE_SOURCE.BEFORE_AVAILABLE_HINT');
      expect(shaded).toHaveAccessibleName('LIVE_SOURCE.BEFORE_AVAILABLE_HINT');
      expect(screen.getByText('LIVE_SOURCE.AVAILABLE_FROM')).toBeInTheDocument();
    });

    it('moves a seek or playback before it to where the media begins', async () => {
      playerState.duration = 3600;
      playerState.tamsMediaStartTime = 1761200000;
      renderPlayer(withAvailableFrom());
      await screen.findByTestId('live-source-unavailable-range');
      await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));

      events().onSeek(100);
      expect(seek).toHaveBeenLastCalledWith(600);
      events().onTimeUpdate(599.8);
      expect(seek).toHaveBeenCalledTimes(1);
      events().onTimeUpdate(300);
      expect(seek).toHaveBeenCalledTimes(2);
      events().onSeek(900);
      expect(seek).toHaveBeenCalledTimes(2);
    });

    it('shades nothing and moves nothing when the load began after it', async () => {
      playerState.duration = 3600;
      playerState.tamsMediaStartTime = 1761201000;
      renderPlayer(withAvailableFrom());
      await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));

      expect(screen.queryByTestId('live-source-availability')).toBeNull();
      events().onSeek(0);
      expect(seek).not.toHaveBeenCalled();
    });

    it('shades nothing for a store that does not report it', async () => {
      playerState.duration = 3600;
      playerState.tamsMediaStartTime = 1761200000;
      renderPlayer(asset('live'));
      await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));

      expect(screen.queryByTestId('live-source-availability')).toBeNull();
      events().onSeek(0);
      expect(seek).not.toHaveBeenCalled();
    });
  });

  describe('on a real clock', () => {
    const withClock = (kind: string) => {
      get.mockImplementation(async (url: string) => {
        if (url === 'assets/asset-1') {
          const raw = rawAsset('live');
          raw.data.mediaTimeline = { ...raw.data.mediaTimeline, clock: { kind } };
          return raw;
        }
        throw new Error(`unexpected GET ${url}`);
      });
      const a = asset('live');
      a.mediaTimeline = { ...a.mediaTimeline!, clock: { kind } };
      return a;
    };
    const timeStore = () => lastOptions().timeStore as PlayerTimeStore;

    beforeEach(() => setPreferredTimeZone('America/New_York'));
    afterEach(() => setPreferredTimeZone(null));

    it('says when the frame under the playhead was recorded, with the local offset', async () => {
      playerState.duration = 3600;
      // The load began 10 s into the hour: hour time = player time + 10.
      playerState.tamsMediaStartTime = 1761200010;
      renderPlayer(withClock('epoch_tai'));

      // start 1761200000 TAI is 06:12:43 UTC (TAI − UTC = 37 s), 02:12:43 in New York.
      const line = await screen.findByTestId('live-source-recorded-at');
      expect(line).toHaveTextContent('LIVE_SOURCE.RECORDED_AT 2025-10-23T02:12:53-04:00');
      act(() => timeStore().getState().setCurrentTime(61));
      expect(line).toHaveTextContent('LIVE_SOURCE.RECORDED_AT 2025-10-23T02:13:54-04:00');
    });

    it('says nothing for an unknown clock', async () => {
      playerState.tamsMediaStartTime = 1761200000;
      renderPlayer(withClock('unknown'));
      await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));

      expect(screen.queryByTestId('live-source-recorded-at')).toBeNull();
    });
  });

  describe("with the hour's filmstrip", () => {
    const fetchMock = vi.fn();
    const blobs = new Map<string, Blob>();
    let blobCount = 0;
    const revoked: string[] = [];

    beforeEach(() => {
      hasFilmstrip = true;
      fetchMock.mockReset();
      fetchMock.mockImplementation(async (url: string) => {
        if (url === VTT_URL) return new Response(STORED_VTT, { status: 200 });
        return new Response('', { status: 404 });
      });
      vi.stubGlobal('fetch', fetchMock);
      blobs.clear();
      revoked.length = 0;
      vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) => {
        const url = `blob:${ORIGIN}/track-${(blobCount += 1)}`;
        blobs.set(url, blob as Blob);
        return url;
      });
      vi.spyOn(URL, 'revokeObjectURL').mockImplementation((url) => {
        revoked.push(url);
      });
    });

    afterEach(() => {
      vi.unstubAllGlobals();
      vi.restoreAllMocks();
    });

    it('passes the stored track as is when the load began at the timeline start', async () => {
      playerState.tamsMediaStartTime = 1761200000;
      renderPlayer(asset('live'));

      await waitFor(() => expect(lastOptions().thumbnailVttUrl).toBe(VTT_URL));
      expect(filmstripResolves()[0]![1]).toEqual({ accepts: [FILMSTRIP] });
      // Nothing to rewrite: Omakase reads the VTT and its relative targets itself.
      expect(fetchMock).not.toHaveBeenCalled();
    });

    it('passes no track until the load has started', async () => {
      playerState.tamsMediaStartTime = null;
      renderPlayer(asset('live'));

      await waitFor(() => expect(lastOptions().url).toBe(`${ORIGIN}/v1/${LIVE_MANIFEST}`));
      await waitFor(() => expect(filmstripResolves()).toHaveLength(1));
      expect(lastOptions().thumbnailVttUrl).toBeUndefined();
    });

    it('shifts the track into player time when the load began later', async () => {
      // A sliding live hour that began 10 minutes into the timeline.
      playerState.tamsMediaStartTime = 1761200600;
      renderPlayer(asset('live'));

      await waitFor(() => expect(String(lastOptions().thumbnailVttUrl)).toMatch(/^blob:/));
      expect(fetchMock).toHaveBeenCalledWith(
        VTT_URL,
        expect.objectContaining({ credentials: 'include' })
      );
      const blob = blobs.get(String(lastOptions().thumbnailVttUrl))!;
      expect(blob.type).toBe('text/vtt');
      // jsdom's Blob has no `text()`.
      const text = await new Promise<string>((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.readAsText(blob);
      });
      // The cue that ended at the load's start is gone; the next starts at 0, with its
      // frame made absolute against the managed VTT's URL.
      expect(text).toBe(
        ['WEBVTT', '', '00:00:00.000 --> 00:00:02.000', `${FRAMES}/00600000.jpg`, ''].join('\n')
      );
    });

    it('re-reads the filmstrip when the head moves', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      playerState.tamsMediaStartTime = 1761200000;
      let head = '1761203600000000000';
      get.mockImplementation(async (url: string) => {
        if (url === 'assets/asset-1') {
          const raw = rawAsset('live');
          raw.data.mediaTimeline = { ...raw.data.mediaTimeline, head };
          return raw;
        }
        throw new Error(`unexpected GET ${url}`);
      });
      renderPlayer(asset('live'));
      await waitFor(() => expect(lastOptions().thumbnailVttUrl).toBe(VTT_URL));
      expect(filmstripResolves()).toHaveLength(1);

      head = '1761203660000000000';
      await act(async () => {
        await vi.advanceTimersByTimeAsync(LIVE_SOURCE_FALLBACK_POLL_MS);
      });
      await waitFor(() => expect(filmstripResolves()).toHaveLength(2));
    });
  });

  it('says so when there is nothing playable yet', async () => {
    post.mockResolvedValue({ data: { representationId: 'rep-src', components: [] } });
    renderPlayer(asset('live'));
    expect(await screen.findByText('PLAYER.LIVE_SOURCE.UNAVAILABLE')).toBeInTheDocument();
    expect(lastOptions().url).toBe('');
  });
});
