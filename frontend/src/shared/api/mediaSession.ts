/**
 * useMediaSession — the tenant-scoped CloudFront media-session bootstrap.
 *
 * Every unsigned `/media/{thumb,proxy,tiles}/*` read (card thumbnails, hover
 * proxies, DZI tiles) is authorized by the `CloudFront-*` signed cookies that
 * `POST /v1/media/access-session` mints. Without this call the media plane
 * answers 403 MissingKey and every thumbnail is a broken image.
 *
 * Mount ONCE in the authenticated shell (AppLayout). Behavior:
 * - mints on login and re-mints when the active tenant changes (cookies are
 *   tenant-scoped: /media/*\/tenant/{tenantId}/*)
 * - remembers when the cookies expire (localStorage, per user and tenant). The
 *   cookies are HttpOnly, so the page cannot see them; without this every page
 *   load minted again and its first media requests raced the mint (403 MissingKey,
 *   then a retry). A load with a known-good session uses it at once and mints only
 *   when it is due.
 * - schedules a refresh at 80% of the returned TTL so the session never
 *   lapses mid-browse, and checks again when a sleeping tab becomes visible
 * - sign-out ends the session: {@link endMediaSession} expires the cookies
 * - 503 MEDIA_DELIVERY_NOT_CONFIGURED (environment without the signing
 *   plane) stops silently; transient failures retry with backoff
 *
 * The call is same-origin (the SPA and /media/* share one CloudFront
 * domain), so the browser applies the Set-Cookie headers directly.
 */

import { useEffect } from 'react';
import { api } from './apiClient';
import { ApiError } from './errors';
import { logger } from '@/utils/logger';

interface MediaAccessSession {
  expiresAt: number;
  ttlSeconds: number;
}

/** Fallback TTL when the response omits one (matches the backend default). */
const DEFAULT_TTL_SECONDS = 3600;
/** Refresh at this fraction of the TTL. */
const REFRESH_FRACTION = 0.8;
/** Retry delay after a transient mint failure. */
const RETRY_DELAY_MS = 60_000;

/**
 * Elements already retried under the current session.
 *
 * A retry is for "this failed because the cookies were not there yet", which can
 * only be true once. Without this a genuinely missing object would reload forever
 * — each retry fires another `error`, which would schedule another retry.
 */
let retriedElements = new WeakSet<Element>();

/**
 * Whether `src` addresses the media plane, and so is authorized by the signed cookies.
 *
 * BOTH spellings have to be recognised, and that is the whole point of this helper
 * existing rather than a `startsWith('/media/')` at each call site:
 *
 * - `/media/thumb/…` — relative. What card thumbnails, posters and DZI tiles render.
 * - `https://{app-origin}/media/proxy/…` — absolute, same origin. What the PLAYERS get,
 *   because `toSameOriginMediaUrl` must hand Omakase an absolute URL: the library's format
 *   detection runs `new URL(url).pathname` to read the file extension, and a relative URL
 *   throws there and yields no format candidates at all.
 *
 * Those two requirements pull in opposite directions, and the relative-only check silently
 * lost. Absolute player URLs stopped matching, so a `<video>` whose first range read
 * preceded the cookie mint was no longer healed — it just stayed black, with no poster
 * behind it once the card had already revealed the player. Same origin, same cookie, same
 * cache key; only the spelling of the src differed.
 *
 * Cross-origin `/media/*` is deliberately NOT matched: a cookie cannot flow there, so that
 * path is signed per-URL instead and a retry would fail identically.
 */
export function isSignedMediaSrc(src: string): boolean {
  if (src.startsWith('/media/')) return true;
  try {
    const url = new URL(src, window.location.origin);
    return url.origin === window.location.origin && url.pathname.startsWith('/media/');
  } catch {
    // Not a parseable URL — nothing to retry.
    return false;
  }
}

/** The `/media/` src of an element the media plane authorizes, or null. */
function signedMediaSrc(node: EventTarget | null): { el: Element; src: string } | null {
  if (!(node instanceof Element)) return null;
  const el =
    node instanceof HTMLSourceElement && node.parentElement instanceof HTMLMediaElement
      ? node.parentElement
      : node;
  const carrier = node instanceof HTMLSourceElement ? node : el;
  if (
    !(carrier instanceof HTMLImageElement) &&
    !(carrier instanceof HTMLMediaElement) &&
    !(carrier instanceof HTMLSourceElement)
  ) {
    return null;
  }
  const src = carrier.getAttribute('src') ?? '';
  return isSignedMediaSrc(src) ? { el, src } : null;
}

/**
 * Re-request one element's media. `<img>` re-evaluates src/srcset on assignment;
 * a media element needs an explicit `load()` to pick the new request up.
 */
function reload(el: Element, src: string): void {
  if (el instanceof HTMLImageElement) {
    el.src = '';
    el.src = src;
    return;
  }
  if (el instanceof HTMLMediaElement) {
    // Re-assigning the same src is a no-op on a media element; load() is what
    // restarts the resource selection algorithm.
    el.load();
  }
}

/**
 * Re-trigger loading of /media/* media that failed BEFORE the cookies existed
 * (the first page render races the mint; `<img>` never retries on its own).
 * Resetting src re-evaluates src/srcset with the cookies now present.
 * Idempotent — healthy images are untouched.
 *
 * This is a point-in-time sweep and therefore only catches what has ALREADY
 * failed. Anything still in flight when it runs has `complete === false`, gets
 * skipped, and then fails a few milliseconds later with nothing left to heal it —
 * which is exactly what happened on a dev environment, where the mint took 1.2 s and won the
 * race against the first thumbnail by 184 ms. {@link watchForMediaErrors} covers
 * that window; this sweep still handles anything that failed before the listener
 * was attached.
 */
export function retryBrokenMediaImages(root: Document = document): number {
  let retried = 0;
  for (const img of Array.from(root.querySelectorAll<HTMLImageElement>('img'))) {
    const src = img.getAttribute('src') ?? '';
    if (!isSignedMediaSrc(src)) continue;
    if (img.complete && img.naturalWidth === 0) {
      retriedElements.add(img);
      reload(img, src);
      retried += 1;
    }
  }
  return retried;
}

/**
 * Heal `/media/*` elements that fail AFTER the cookies land.
 *
 * Media `error` events do not bubble, so this listens in the capture phase on the
 * document. Each element is retried at most once per session — a second failure is
 * a real one (missing object, wrong tenant) and must be allowed to stay broken
 * rather than loop.
 *
 * Returns a detach function.
 */
export function watchForMediaErrors(
  root: Document = document,
  onRetry?: (src: string) => void
): () => void {
  const onError = (event: Event): void => {
    const hit = signedMediaSrc(event.target);
    if (!hit || retriedElements.has(hit.el)) return;
    retriedElements.add(hit.el);
    // A session taken from storage may be stale (cookies cleared, another
    // browser profile): the first media failure re-mints, and the element is
    // reloaded once the new cookies exist rather than straight into another 403.
    const suspect = onSuspectSession?.();
    if (suspect) {
      void suspect.then(() => reload(hit.el, hit.src));
    } else {
      reload(hit.el, hit.src);
    }
    onRetry?.(hit.src);
  };
  root.addEventListener('error', onError, true);
  return () => root.removeEventListener('error', onError, true);
}

export interface UseMediaSessionOptions {
  /** Only mint while authenticated. */
  enabled: boolean;
  /** Re-mint when the active tenant changes (cookies are tenant-scoped). */
  tenantId?: string | null;
  /** The signed-in user: a remembered session is only reused by the same user. */
  userId?: string | null;
}

// Remembered sessions

/** Where the current cookies' owner and expiry are kept. */
export const MEDIA_SESSION_STORAGE_KEY = 'ml.mediaSession.v1';

/**
 * A remembered session is reused only with at least this long left, so nothing
 * loaded on it can outlive the cookies before the refresh lands.
 */
const MIN_REMAINING_SECONDS = 15 * 60;

interface StoredMediaSession {
  tenantId: string;
  userId: string;
  /** Epoch seconds, as the mint returns it. */
  expiresAt: number;
  ttlSeconds: number;
}

function nowSeconds(): number {
  return Math.floor(Date.now() / 1000);
}

/**
 * The remembered session for this user and tenant, when its cookies still have
 * {@link MIN_REMAINING_SECONDS} left. One record, not one per tenant: the cookies
 * share one name and path, so a mint for another tenant replaced them.
 */
export function readStoredMediaSession(
  tenantId: string,
  userId: string
): StoredMediaSession | null {
  try {
    const raw = window.localStorage.getItem(MEDIA_SESSION_STORAGE_KEY);
    if (!raw) return null;
    const stored = JSON.parse(raw) as Partial<StoredMediaSession>;
    if (stored.tenantId !== tenantId || stored.userId !== userId) return null;
    if (typeof stored.expiresAt !== 'number' || typeof stored.ttlSeconds !== 'number') return null;
    if (stored.expiresAt - nowSeconds() < MIN_REMAINING_SECONDS) return null;
    return stored as StoredMediaSession;
  } catch {
    // Storage unavailable (private mode) or malformed: mint as before.
    return null;
  }
}

function storeMediaSession(session: StoredMediaSession): void {
  try {
    window.localStorage.setItem(MEDIA_SESSION_STORAGE_KEY, JSON.stringify(session));
  } catch {
    // Best effort: without storage every load mints, which still works.
  }
}

/** Forget the remembered session (sign-out, or cookies found missing). */
export function clearStoredMediaSession(): void {
  try {
    window.localStorage.removeItem(MEDIA_SESSION_STORAGE_KEY);
  } catch {
    // Nothing to clear.
  }
}

/**
 * Set by the mounted session while it runs on a REMEMBERED session it has not
 * verified this page: the first media failure means the cookies may be gone, so
 * it re-mints once and returns a promise for the new cookies. Null otherwise.
 */
let onSuspectSession: (() => Promise<void> | null) | null = null;

/**
 * Wait before retrying a `/media/*` read that just failed.
 *
 * Retry sites (the image viewer, the PDF viewer, key art) retry once "behind the
 * mint". With a remembered session, readiness is already resolved, so waiting on
 * {@link whenMediaSessionReady} alone retried straight into a second 403 when the
 * cookies had gone (cleared by the user, another profile). This re-mints first when
 * the session is still unverified, then waits for readiness. Bounded like
 * `whenMediaSessionReady`; never rejects.
 */
export function whenMediaRetryIsWorthIt(timeoutMs?: number): Promise<void> {
  const remint = onSuspectSession?.();
  if (remint) return remint.then(() => whenMediaSessionReady(timeoutMs));
  return whenMediaSessionReady(timeoutMs);
}

/** How long sign-out waits for the cookies to be expired before moving on. */
const END_TIMEOUT_MS = 2000;

/**
 * End the media session at sign-out, while the caller is still authenticated.
 *
 * Forgets the remembered session and asks the server to expire the cookies (they
 * are HttpOnly, so the page cannot delete them itself). Bounded and never throws:
 * sign-out must not wait on, or fail because of, the media plane. If the call does
 * not land, the cookies still lapse at their expiry.
 */
export async function endMediaSession(timeoutMs = END_TIMEOUT_MS): Promise<void> {
  clearStoredMediaSession();
  resetMediaSessionReady();
  try {
    await Promise.race([
      api.delete('media/access-session'),
      new Promise<void>((resolve) => setTimeout(resolve, timeoutMs)),
    ]);
  } catch (error) {
    logger.info('[MediaSession] could not expire the media cookies at sign-out', {
      error: ApiError.isApiError(error) ? error.status : String(error),
    });
  }
}

// Readiness, for consumers that FETCH /media/* rather than render it

/**
 * Resolves once the cookies exist (or once we know they never will).
 *
 * The DOM repair above — the sweep plus the error listener — heals `<img>` and
 * `<video>`, because those expose an `error` event and can be re-requested. A
 * `fetch()` has neither: it rejects into whatever called it, and a caching data
 * layer will remember the failure. The search results grid reads the filmstrip
 * WebVTT with `fetch` to pick a moment's poster frame, and on a cold load it lost
 * the race against the mint and got `403 MissingKey` — observed on ml-axa, where
 * one run had posters and the next had none purely on timing.
 *
 * So fetch-based consumers get an explicit signal instead of a retry lottery.
 *
 * It RESOLVES rather than rejects on failure, including the 503 "media plane not
 * provisioned here" case: the contract is "stop waiting", not "the cookies are
 * good". A consumer still has to handle a failed read, because a cookie being
 * minted says nothing about the object existing.
 */
let readyResolve: (() => void) | undefined;
let readyPromise: Promise<void> = new Promise<void>((resolve) => {
  readyResolve = resolve;
});

/** How long a fetch-based consumer waits before giving up on the cookies. */
const READY_TIMEOUT_MS = 10_000;

function markMediaSessionReady(): void {
  readyResolve?.();
  readyResolve = undefined;
}

/** Reset readiness for a new tenant, whose cookies are a different grant. */
function resetMediaSessionReady(): void {
  readyPromise = new Promise<void>((resolve) => {
    readyResolve = resolve;
  });
}

/**
 * Await the media-session cookies before fetching an unsigned `/media/*` URL.
 *
 * Bounded: after {@link READY_TIMEOUT_MS} it resolves anyway, so a caller can
 * never hang on a mint that is not coming (unauthenticated, or an environment
 * with no media plane). The caller's own error handling covers what happens next.
 */
export function whenMediaSessionReady(timeoutMs = READY_TIMEOUT_MS): Promise<void> {
  return new Promise<void>((resolve) => {
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(finish, timeoutMs);
    // If readiness wins, clear the fallback immediately. Promise.race left one
    // live 10-second timer per caller; a search page can create dozens at once
    // while prefetching moment-card filmstrips.
    void readyPromise.then(finish);
  });
}

export function useMediaSession({ enabled, tenantId, userId }: UseMediaSessionOptions): void {
  useEffect(() => {
    if (!enabled) return;

    let cancelled = false;
    let timer: number | undefined;
    let detachErrorWatch: (() => void) | undefined;
    let minting: Promise<void> | null = null;
    // True while running on a remembered session nothing on this page has verified.
    let unverified = false;

    // A new session means new cookies, so every element deserves one more chance.
    retriedElements = new WeakSet<Element>();

    const attachErrorWatch = () => {
      detachErrorWatch ??= watchForMediaErrors(document, (src) =>
        logger.debug('[MediaSession] retried media that failed pre-cookie', { src })
      );
    };

    const schedule = (delayMs: number) => {
      if (cancelled) return;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => void mint(), Math.max(0, delayMs));
    };

    /** When the cookies of a session expiring at `expiresAt` should be replaced. */
    const refreshDelayMs = (expiresAt: number, ttl: number) =>
      Math.max(60, expiresAt - (1 - REFRESH_FRACTION) * ttl - nowSeconds()) * 1000;

    const mint = (): Promise<void> => {
      minting ??= (async () => {
        try {
          const session = await api.post<MediaAccessSession>('media/access-session');
          const ttl = session?.ttlSeconds ?? DEFAULT_TTL_SECONDS;
          const expiresAt = session?.expiresAt || nowSeconds() + ttl;
          if (cancelled) return;
          unverified = false;
          if (tenantId && userId) {
            storeMediaSession({ tenantId, userId, expiresAt, ttlSeconds: ttl });
          }
          // Two halves of the same job. The sweep heals what has ALREADY failed;
          // the listener heals what is still in flight right now and fails a moment
          // from now. Only the pair closes the first-render race — the sweep alone
          // left a cold load with every thumbnail broken until the user refreshed.
          markMediaSessionReady();
          retryBrokenMediaImages();
          attachErrorWatch();
          schedule(Math.max(60, ttl * REFRESH_FRACTION) * 1000);
        } catch (error) {
          // 503 = the media signing plane isn't provisioned here — permanent
          // for this environment, stop silently (media falls back to icons).
          if (ApiError.isApiError(error) && error.status === 503) {
            logger.info('[MediaSession] media delivery not configured; skipping');
            // Release waiters: there will never be a cookie here, and leaving them
            // parked would stall every fetch-based consumer for the whole timeout.
            markMediaSessionReady();
            return;
          }
          logger.warn('[MediaSession] mint failed; retrying', {
            error: ApiError.isApiError(error) ? error.toJSON() : String(error),
          });
          schedule(RETRY_DELAY_MS);
        } finally {
          minting = null;
        }
      })();
      return minting;
    };

    const stored = tenantId && userId ? readStoredMediaSession(tenantId, userId) : null;
    if (stored) {
      // The cookies from the last mint are still good: media can load right away,
      // with no mint on the critical path. Refresh when it is due.
      unverified = true;
      markMediaSessionReady();
      attachErrorWatch();
      schedule(refreshDelayMs(stored.expiresAt, stored.ttlSeconds));
    } else {
      void mint();
    }

    onSuspectSession = () => {
      if (!unverified) return null;
      // The remembered cookies did not work: forget them and mint once.
      unverified = false;
      clearStoredMediaSession();
      window.clearTimeout(timer);
      return mint();
    };

    // A sleeping tab's timers are throttled; on wake, refresh if the session is
    // gone or due rather than letting media fail first.
    const onVisible = () => {
      if (document.visibilityState !== 'visible' || minting) return;
      const current = tenantId && userId ? readStoredMediaSession(tenantId, userId) : null;
      if (!current) {
        void mint();
        return;
      }
      if (refreshDelayMs(current.expiresAt, current.ttlSeconds) <= 60_000) void mint();
    };
    document.addEventListener('visibilitychange', onVisible);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      detachErrorWatch?.();
      document.removeEventListener('visibilitychange', onVisible);
      onSuspectSession = null;
      // The next mount mints again — for a different tenant, that is a different
      // grant, so waiters must not be handed the previous tenant's readiness.
      resetMediaSessionReady();
    };
  }, [enabled, tenantId, userId]);
}
