/**
 * useMediaSession — media-cookie bootstrap behavior.
 *
 * Locks in:
 * 1. Mints on mount when authenticated; schedules a refresh at 80% TTL.
 * 2. 503 (media plane not configured) stops silently — no retry loop.
 * 3. Tenant switch re-mints (cookies are tenant-scoped).
 * 4. `whenMediaSessionReady` releases fetch-based consumers — on a successful
 *    mint, on a 503, and on a timeout — so none of them can hang.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook } from '@testing-library/react';
import {
  useMediaSession,
  retryBrokenMediaImages,
  watchForMediaErrors,
  whenMediaSessionReady,
  endMediaSession,
  readStoredMediaSession,
  MEDIA_SESSION_STORAGE_KEY,
  whenMediaRetryIsWorthIt,
} from '../mediaSession';
import { api } from '../apiClient';
import { ApiError } from '../errors';

vi.mock('../apiClient', () => ({
  api: { post: vi.fn(), delete: vi.fn() },
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

const mockPost = vi.mocked(api.post);
const mockDelete = vi.mocked(api.delete);

beforeEach(() => {
  vi.useFakeTimers();
  mockPost.mockReset();
  mockDelete.mockReset();
  window.localStorage.clear();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('useMediaSession', () => {
  it('mints on mount and refreshes at 80% of the TTL', async () => {
    mockPost.mockResolvedValue({ expiresAt: 0, ttlSeconds: 100 });

    renderHook(() => useMediaSession({ enabled: true, tenantId: 't-1' }));
    await vi.advanceTimersByTimeAsync(0);
    expect(mockPost).toHaveBeenCalledTimes(1);
    expect(mockPost).toHaveBeenCalledWith('media/access-session');

    // 80% of 100s = 80s → second mint.
    await vi.advanceTimersByTimeAsync(80_000);
    expect(mockPost).toHaveBeenCalledTimes(2);
  });

  it('does nothing while unauthenticated', async () => {
    renderHook(() => useMediaSession({ enabled: false, tenantId: 't-1' }));
    await vi.advanceTimersByTimeAsync(1000);
    expect(mockPost).not.toHaveBeenCalled();
  });

  it('stops silently on 503 (plane not configured)', async () => {
    mockPost.mockRejectedValue(
      new ApiError({
        status: 503,
        error: {
          code: 'MEDIA_DELIVERY_NOT_CONFIGURED',
          message: 'not configured',
          correlationId: 'c-1',
          timestamp: '2026-07-23T00:00:00Z',
        },
      })
    );

    renderHook(() => useMediaSession({ enabled: true, tenantId: 't-1' }));
    await vi.advanceTimersByTimeAsync(0);
    expect(mockPost).toHaveBeenCalledTimes(1);

    // No retry, ever.
    await vi.advanceTimersByTimeAsync(10 * 60_000);
    expect(mockPost).toHaveBeenCalledTimes(1);
  });

  it('retries transient failures after a delay', async () => {
    mockPost.mockRejectedValueOnce(new Error('network')).mockResolvedValue({
      expiresAt: 0,
      ttlSeconds: 3600,
    });

    renderHook(() => useMediaSession({ enabled: true, tenantId: 't-1' }));
    await vi.advanceTimersByTimeAsync(0);
    expect(mockPost).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(60_000);
    expect(mockPost).toHaveBeenCalledTimes(2);
  });

  it('re-mints when the active tenant changes', async () => {
    mockPost.mockResolvedValue({ expiresAt: 0, ttlSeconds: 3600 });

    const { rerender } = renderHook(
      ({ tenantId }: { tenantId: string }) => useMediaSession({ enabled: true, tenantId }),
      { initialProps: { tenantId: 't-1' } }
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(mockPost).toHaveBeenCalledTimes(1);

    rerender({ tenantId: 't-2' });
    await vi.advanceTimersByTimeAsync(0);
    expect(mockPost).toHaveBeenCalledTimes(2);
  });
});

describe('retryBrokenMediaImages', () => {
  it('resets only broken /media/ images (healthy + non-media untouched)', () => {
    document.body.innerHTML = `
      <img id="broken" src="/media/thumb/t/a/thumbnail.webp" />
      <img id="healthy" src="/media/thumb/t/b/thumbnail.webp" />
      <img id="other" src="/logo.png" />
    `;
    const broken = document.getElementById('broken') as HTMLImageElement;
    const healthy = document.getElementById('healthy') as HTMLImageElement;
    const other = document.getElementById('other') as HTMLImageElement;
    // jsdom never loads images — simulate the real load states explicitly.
    Object.defineProperty(broken, 'complete', { value: true });
    Object.defineProperty(broken, 'naturalWidth', { value: 0 });
    Object.defineProperty(healthy, 'complete', { value: true });
    Object.defineProperty(healthy, 'naturalWidth', { value: 512 });
    Object.defineProperty(other, 'complete', { value: true });
    Object.defineProperty(other, 'naturalWidth', { value: 0 });
    const otherSrcBefore = other.src;

    const retried = retryBrokenMediaImages();
    // Only the broken /media/ one is retried; its src attribute round-trips.
    expect(retried).toBe(1);
    expect(broken.getAttribute('src')).toBe('/media/thumb/t/a/thumbnail.webp');
    expect(healthy.getAttribute('src')).toBe('/media/thumb/t/b/thumbnail.webp');
    expect(other.src).toBe(otherSrcBefore);
  });

  it('sweeps a broken ABSOLUTE same-origin /media/ image too', () => {
    // Posters are rendered relative today, but nothing stops a caller handing the
    // sweep an absolute same-origin URL — and the two spellings address the same
    // object under the same cookie, so they must heal alike.
    const src = `${window.location.origin}/media/thumb/t/a/thumbnail.webp`;
    document.body.innerHTML = `<img id="abs" src="${src}" />`;
    const abs = document.getElementById('abs') as HTMLImageElement;
    Object.defineProperty(abs, 'complete', { value: true });
    Object.defineProperty(abs, 'naturalWidth', { value: 0 });

    expect(retryBrokenMediaImages()).toBe(1);
    expect(abs.getAttribute('src')).toBe(src);
  });
});

describe('watchForMediaErrors — the window the sweep cannot see', () => {
  /**
   * `retryBrokenMediaImages` is a point-in-time sweep, so it only heals what has
   * ALREADY failed. An element still in flight when it runs has
   * `complete === false`, is skipped, and then fails a few milliseconds later with
   * nothing left to retry it. Measured on a dev environment: the mint took 1201 ms and beat
   * the first thumbnail by 184 ms — lose that race and every thumbnail 403s until
   * the user refreshes.
   */
  it('retries a /media/ image that fails after the sweep has run', () => {
    document.body.innerHTML = `<img id="late" src="/media/thumb/t/a/thumbnail.webp" />`;
    const late = document.getElementById('late') as HTMLImageElement;
    // Still in flight: the sweep skips it.
    Object.defineProperty(late, 'complete', { value: false, configurable: true });
    expect(retryBrokenMediaImages()).toBe(0);

    const retries: string[] = [];
    const detach = watchForMediaErrors(document, (src) => retries.push(src));
    late.dispatchEvent(new Event('error'));
    detach();

    expect(retries).toEqual(['/media/thumb/t/a/thumbnail.webp']);
    expect(late.getAttribute('src')).toBe('/media/thumb/t/a/thumbnail.webp');
  });

  it('retries an element at most once, so a genuinely missing object cannot loop', () => {
    document.body.innerHTML = `<img id="gone" src="/media/thumb/t/a/missing.webp" />`;
    const gone = document.getElementById('gone') as HTMLImageElement;

    const retries: string[] = [];
    const detach = watchForMediaErrors(document, (src) => retries.push(src));
    gone.dispatchEvent(new Event('error'));
    gone.dispatchEvent(new Event('error'));
    gone.dispatchEvent(new Event('error'));
    detach();

    expect(retries).toHaveLength(1);
  });

  it('ignores errors from elements that are not media-plane reads', () => {
    document.body.innerHTML = `
      <img id="logo" src="/logo.png" />
      <script id="s" src="/assets/index.js"></script>
    `;
    const retries: string[] = [];
    const detach = watchForMediaErrors(document, (src) => retries.push(src));
    document.getElementById('logo')!.dispatchEvent(new Event('error'));
    document.getElementById('s')!.dispatchEvent(new Event('error'));
    detach();

    expect(retries).toEqual([]);
  });

  it('reloads a <video> rather than reassigning its src', () => {
    document.body.innerHTML = `<video id="v" src="/media/proxy/t/a/proxy.mp4"></video>`;
    const video = document.getElementById('v') as HTMLVideoElement;
    const load = vi.fn();
    video.load = load;

    const detach = watchForMediaErrors(document);
    video.dispatchEvent(new Event('error'));
    detach();

    // Re-assigning the same src is a no-op on a media element; load() is what
    // restarts resource selection.
    expect(load).toHaveBeenCalledTimes(1);
  });

  it('heals a player whose src is an ABSOLUTE same-origin /media/ URL', () => {
    /*
      The regression this guards. `toSameOriginMediaUrl` must hand Omakase an ABSOLUTE
      URL — its format detection parses the URL to read the file extension, and a
      relative one throws there and leaves the library with no format candidates. But
      the healer matched only `startsWith('/media/')`, so the moment player URLs became
      absolute they stopped being healed: a `<video>` whose first read lost the race
      with the cookie mint stayed black, and because the card had already revealed the
      player there was no poster left behind it.

      Same origin, same cookie, same cache key as the relative spelling — the only
      difference is how the src is written, which must not decide whether it is healed.
    */
    const src = `${window.location.origin}/media/proxy/t/a/proxy.mp4`;
    document.body.innerHTML = `<video id="v" src="${src}"></video>`;
    const video = document.getElementById('v') as HTMLVideoElement;
    const load = vi.fn();
    video.load = load;

    const retries: string[] = [];
    const detach = watchForMediaErrors(document, (s) => retries.push(s));
    video.dispatchEvent(new Event('error'));
    detach();

    expect(load).toHaveBeenCalledTimes(1);
    expect(retries).toEqual([src]);
  });

  it('leaves CROSS-origin /media/ alone, because no cookie can flow there', () => {
    // That path is signed per-URL instead, so a retry would fail identically —
    // and retrying it would burn the element's one allowed attempt.
    document.body.innerHTML = `<video id="v" src="https://other.example.com/media/proxy/t/a/proxy.mp4"></video>`;
    const video = document.getElementById('v') as HTMLVideoElement;
    const load = vi.fn();
    video.load = load;

    const retries: string[] = [];
    const detach = watchForMediaErrors(document, (s) => retries.push(s));
    video.dispatchEvent(new Event('error'));
    detach();

    expect(load).not.toHaveBeenCalled();
    expect(retries).toEqual([]);
  });

  it('heals the parent media element when a <source> fails', () => {
    document.body.innerHTML = `<video id="v"><source id="src" src="/media/proxy/t/a/proxy.mp4" /></video>`;
    const video = document.getElementById('v') as HTMLVideoElement;
    const load = vi.fn();
    video.load = load;

    const detach = watchForMediaErrors(document);
    document.getElementById('src')!.dispatchEvent(new Event('error'));
    detach();

    expect(load).toHaveBeenCalledTimes(1);
  });

  it('stops healing once detached', () => {
    document.body.innerHTML = `<img id="a" src="/media/thumb/t/a/one.webp" />`;
    const retries: string[] = [];
    const detach = watchForMediaErrors(document, (src) => retries.push(src));
    detach();
    document.getElementById('a')!.dispatchEvent(new Event('error'));

    expect(retries).toEqual([]);
  });
});

// Readiness for fetch-based consumers

/**
 * These exist because of a race observed on a real deployment: the search grid
 * fetches a filmstrip WebVTT off the cookie-gated `/media/*` plane to pick a
 * moment's poster frame, and on a cold load it beat the mint and got
 * `403 MissingKey`. One run drew every poster, the next drew none.
 *
 * The DOM repair path cannot help a `fetch` — there is no `error` event to hook
 * and no element to re-request — so the signal below is what fetch-based
 * consumers wait on.
 */
describe('whenMediaSessionReady', () => {
  /**
   * Resolved-or-not, without awaiting, so a pending promise cannot hang the test.
   *
   * Flushes SEVERAL microtask ticks rather than one: `whenMediaSessionReady` wraps
   * its promise in a `Promise.race`, so an already-resolved signal still needs a
   * few hops to surface. A single-tick probe reported a resolved promise as
   * pending — a false negative that looked exactly like the bug under test.
   */
  async function settled(promise: Promise<void>): Promise<boolean> {
    let done = false;
    void promise.then(() => {
      done = true;
    });
    for (let i = 0; i < 5; i += 1) await Promise.resolve();
    return done;
  }

  it('releases waiters once a mint succeeds', async () => {
    mockPost.mockResolvedValue({ expiresAt: 0, ttlSeconds: 3600 });
    const { unmount } = renderHook(() => useMediaSession({ enabled: true, tenantId: 't-1' }));
    await vi.advanceTimersByTimeAsync(0);

    expect(await settled(whenMediaSessionReady())).toBe(true);
    unmount();
  });

  it('clears each fallback timeout when the media session is already ready', async () => {
    mockPost.mockResolvedValue({ expiresAt: 0, ttlSeconds: 3600 });
    const { unmount } = renderHook(() => useMediaSession({ enabled: true, tenantId: 't-1' }));
    await vi.advanceTimersByTimeAsync(0);
    const baselineTimers = vi.getTimerCount(); // the scheduled session refresh

    // A search result page can request one waiter per moment-card filmstrip.
    // They resolve immediately here and must not leave 10-second timers behind.
    await Promise.all(Array.from({ length: 50 }, () => whenMediaSessionReady()));
    expect(vi.getTimerCount()).toBe(baselineTimers);
    unmount();
  });

  it('releases waiters on a 503, because no cookie is ever coming', async () => {
    // Parking every consumer for the full timeout in an environment with no media
    // plane would stall each one for ten seconds to learn nothing.
    mockPost.mockRejectedValue(
      new ApiError({
        status: 503,
        error: {
          code: 'MEDIA_DELIVERY_NOT_CONFIGURED',
          message: 'not configured',
          correlationId: 'c-2',
          timestamp: '2026-07-23T00:00:00Z',
        },
      })
    );
    const { unmount } = renderHook(() => useMediaSession({ enabled: true, tenantId: 't-1' }));
    await vi.advanceTimersByTimeAsync(0);

    expect(await settled(whenMediaSessionReady())).toBe(true);
    unmount();
  });

  it('resolves on timeout so a caller can never hang', async () => {
    // Nothing mounted, so nothing mints — an unauthenticated page, say.
    const waiter = whenMediaSessionReady(5_000);
    expect(await settled(waiter)).toBe(false);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await settled(waiter)).toBe(true);
  });
});

describe('remembered media session (12 h cookies)', () => {
  const NOW = 1_800_000_000;
  const remember = (extra: Record<string, unknown> = {}) =>
    window.localStorage.setItem(
      MEDIA_SESSION_STORAGE_KEY,
      JSON.stringify({
        tenantId: 't-1',
        userId: 'u-1',
        expiresAt: NOW + 6 * 3600,
        ttlSeconds: 43200,
        ...extra,
      })
    );

  beforeEach(() => {
    vi.setSystemTime(NOW * 1000);
  });

  it('remembers the mint, for this user and tenant only', async () => {
    mockPost.mockResolvedValue({ expiresAt: NOW + 43200, ttlSeconds: 43200 });
    renderHook(() => useMediaSession({ enabled: true, tenantId: 't-1', userId: 'u-1' }));
    await vi.advanceTimersByTimeAsync(0);

    expect(readStoredMediaSession('t-1', 'u-1')?.expiresAt).toBe(NOW + 43200);
    expect(readStoredMediaSession('t-2', 'u-1')).toBeNull();
    expect(readStoredMediaSession('t-1', 'u-2')).toBeNull();
  });

  it('a page load with a remembered session mints nothing and is ready at once', async () => {
    remember();
    renderHook(() => useMediaSession({ enabled: true, tenantId: 't-1', userId: 'u-1' }));
    const ready = vi.fn();
    void whenMediaSessionReady().then(ready);
    await vi.advanceTimersByTimeAsync(0);

    expect(ready).toHaveBeenCalled();
    expect(mockPost).not.toHaveBeenCalled();
  });

  it('refreshes a remembered session at 80% of its lifetime', async () => {
    remember(); // 6 h left of 12: due at 2.4 h left, so in 3.6 h
    mockPost.mockResolvedValue({ expiresAt: NOW + 43200, ttlSeconds: 43200 });
    renderHook(() => useMediaSession({ enabled: true, tenantId: 't-1', userId: 'u-1' }));
    await vi.advanceTimersByTimeAsync(3.6 * 3600 * 1000 - 5000);
    expect(mockPost).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(mockPost).toHaveBeenCalledTimes(1);
  });

  it('mints when the remembered session belongs to someone else or is nearly over', async () => {
    mockPost.mockResolvedValue({ expiresAt: NOW + 43200, ttlSeconds: 43200 });
    for (const extra of [{ userId: 'u-2' }, { tenantId: 't-2' }, { expiresAt: NOW + 600 }]) {
      mockPost.mockClear();
      remember(extra);
      const { unmount } = renderHook(() =>
        useMediaSession({ enabled: true, tenantId: 't-1', userId: 'u-1' })
      );
      await vi.advanceTimersByTimeAsync(0);
      expect(mockPost).toHaveBeenCalledTimes(1);
      unmount();
    }
  });

  it('re-mints once when a remembered session turns out to have no cookies', async () => {
    remember();
    let resolveMint: (v: unknown) => void = () => {};
    mockPost.mockImplementation(() => new Promise((r) => (resolveMint = r)));
    renderHook(() => useMediaSession({ enabled: true, tenantId: 't-1', userId: 'u-1' }));
    await vi.advanceTimersByTimeAsync(0);

    const img = document.createElement('img');
    img.setAttribute('src', '/media/thumb/tenant/t-1/a.webp');
    document.body.appendChild(img);
    const srcSet = vi.spyOn(img, 'src', 'set');
    img.dispatchEvent(new Event('error'));

    // The cookies are gone: forget the record, mint, and reload only after the mint.
    expect(mockPost).toHaveBeenCalledTimes(1);
    expect(window.localStorage.getItem(MEDIA_SESSION_STORAGE_KEY)).toBeNull();
    expect(srcSet).not.toHaveBeenCalled();
    resolveMint({ expiresAt: NOW + 43200, ttlSeconds: 43200 });
    await vi.advanceTimersByTimeAsync(0);
    expect(srcSet).toHaveBeenCalled();
    img.remove();
  });

  it('a viewer retry on a remembered session re-mints before retrying (test deployment: 403 twice)', async () => {
    remember();
    let resolveMint: (v: unknown) => void = () => {};
    mockPost.mockImplementation(() => new Promise((r) => (resolveMint = r)));
    renderHook(() => useMediaSession({ enabled: true, tenantId: 't-1', userId: 'u-1' }));
    await vi.advanceTimersByTimeAsync(0);

    const retry = vi.fn();
    void whenMediaRetryIsWorthIt().then(retry);
    await vi.advanceTimersByTimeAsync(0);
    // Readiness was already resolved by the remembered session; the retry must not
    // go out until the fresh cookies exist.
    expect(mockPost).toHaveBeenCalledTimes(1);
    expect(retry).not.toHaveBeenCalled();
    resolveMint({ expiresAt: NOW + 43200, ttlSeconds: 43200 });
    await vi.advanceTimersByTimeAsync(0);
    expect(retry).toHaveBeenCalled();

    // Once verified by that mint, a later retry waits on nothing new.
    mockPost.mockClear();
    await whenMediaRetryIsWorthIt();
    expect(mockPost).not.toHaveBeenCalled();
  });

  it('refreshes on wake when a sleeping tab let the session lapse', async () => {
    remember();
    mockPost.mockResolvedValue({ expiresAt: NOW + 43200, ttlSeconds: 43200 });
    renderHook(() => useMediaSession({ enabled: true, tenantId: 't-1', userId: 'u-1' }));
    await vi.advanceTimersByTimeAsync(0);
    expect(mockPost).not.toHaveBeenCalled();

    // The clock moves past the expiry without the throttled timer firing.
    vi.setSystemTime((NOW + 7 * 3600) * 1000);
    document.dispatchEvent(new Event('visibilitychange'));
    await vi.advanceTimersByTimeAsync(0);
    expect(mockPost).toHaveBeenCalledTimes(1);
  });

  it('sign-out forgets the session and asks the server to expire the cookies', async () => {
    remember();
    mockDelete.mockResolvedValue(undefined);
    await endMediaSession();
    expect(mockDelete).toHaveBeenCalledWith('media/access-session');
    expect(window.localStorage.getItem(MEDIA_SESSION_STORAGE_KEY)).toBeNull();
  });

  it('sign-out never waits long on, or fails because of, the media plane', async () => {
    remember();
    mockDelete.mockImplementation(() => new Promise(() => {}));
    const done = vi.fn();
    void endMediaSession(2000).then(done);
    await vi.advanceTimersByTimeAsync(2000);
    expect(done).toHaveBeenCalled();

    mockDelete.mockRejectedValue(new Error('offline'));
    await expect(endMediaSession()).resolves.toBeUndefined();
  });
});
