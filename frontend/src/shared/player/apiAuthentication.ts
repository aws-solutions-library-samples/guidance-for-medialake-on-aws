/**
 * The Omakase player's request authentication: the viewer's token on API requests, and
 * ONLY those.
 *
 * A live-source asset plays as TAMS from the media Lambda's per-asset read surface
 * (`{apiBase}/media/tams/{assetId}/…`): the player fetches the source, its flows and
 * their segment lists there, and every one of those requests needs the viewer's bearer
 * token, exactly as an API call made through the API client carries it. The SEGMENT
 * URLs inside the answers are the store's presigned URLs: their authorization rides in
 * the query string, and the store is a third party, so a bearer token sent there is a
 * leaked credential (and an extra `Authorization` header breaks the presigned request).
 *
 * Omakase 1.2 has ONE authentication for the whole page (`OmakasePlayerConfig
 * .authentication`, held in a static and overwritten by every player constructed), and
 * calls it synchronously per URL. So every player passes this same object, and it
 * decides per URL: same origin as the API base AND under its path → token; anything
 * else → no headers. The token is read from a cache that {@link primeApiToken} fills
 * before a TAMS load and that each API request refreshes in the background once it is
 * older than {@link TOKEN_REFRESH_MS}, well inside the token's lifetime.
 */

import { getApiAccessToken, getApiBaseUrl } from '@/shared/api';

/** How old a cached token may be before an API request refreshes it in the background. */
export const TOKEN_REFRESH_MS = 60_000;

function defaultOrigin(): string {
  return typeof window !== 'undefined' ? window.location.origin : 'http://localhost';
}

/** The API base as an absolute URL whose path ends in `/`. */
function apiBase(apiBaseUrl: string, origin: string): URL {
  const withSlash = apiBaseUrl.endsWith('/') ? apiBaseUrl : `${apiBaseUrl}/`;
  return new URL(withSlash, origin);
}

/**
 * An API-base-relative path (`media/tams/{id}/sources/{ref}`, no leading slash — how
 * resolve serves a playback `url`) as an absolute URL against the API base, the way the
 * API client resolves its own request paths. An already-absolute URL is unchanged.
 */
export function resolveApiUrl(
  path: string,
  apiBaseUrl: string,
  origin: string = defaultOrigin()
): string {
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(path)) return path;
  return new URL(path.replace(/^\/+/, ''), apiBase(apiBaseUrl, origin)).toString();
}

/** Whether `url` is a request to the API: its origin and under its base path. */
export function isApiUrl(
  url: string,
  apiBaseUrl: string,
  origin: string = defaultOrigin()
): boolean {
  try {
    const base = apiBase(apiBaseUrl, origin);
    const target = new URL(url, origin);
    return target.origin === base.origin && target.pathname.startsWith(base.pathname);
  } catch {
    return false;
  }
}

/** Omakase's `custom` authentication: `headers(url)` answers a `RequestInit`. */
export interface OmakaseCustomAuthentication {
  type: 'custom';
  headers: (url: string) => { headers: Record<string, string> };
}

export interface ApiAuthenticationOptions {
  /** The API client's base (`/v1`, or an absolute `VITE_API_BASE_URL`). */
  apiBaseUrl: () => string;
  /** The viewer's current access token, or `null` when signed out. */
  getAccessToken: () => Promise<string | null>;
  /** Extra headers every API request carries (e.g. the dev `X-Origin-Verify`). */
  extraApiHeaders?: Record<string, string>;
  /** Resolves a relative base; `window.location.origin` by default. */
  origin?: string;
  /** Clock (tests). */
  now?: () => number;
}

export interface ApiAuthentication {
  /** Hand to every `OmakasePlayer` as `authentication`. */
  authentication: OmakaseCustomAuthentication;
  /** Fill the token cache; resolves once a token (or none) is in hand. Never rejects. */
  prime: () => Promise<void>;
  /**
   * Drop the cached token (sign-out, a failed session). Until the next prime, API
   * requests carry no `Authorization`, so a token never outlives the session it was
   * read for — a different user signing in on the same page gets their own.
   */
  forget: () => void;
}

export function createApiAuthentication(options: ApiAuthenticationOptions): ApiAuthentication {
  const now = options.now ?? Date.now;
  let token: string | null = null;
  let fetchedAt = Number.NEGATIVE_INFINITY;
  let inFlight: Promise<void> | null = null;
  // Bumped by `forget`: a refresh that started before it must not write back a token
  // read for the session that has just ended.
  let generation = 0;

  const refresh = (): Promise<void> => {
    if (inFlight) return inFlight;
    const started = generation;
    inFlight = options
      .getAccessToken()
      .then((value) => {
        if (started !== generation) return;
        token = value;
        fetchedAt = now();
      })
      // Never rejects: a load waits on `prime`, and a rejected prime left the player
      // spinning with no error. Without a token the request goes out bare, the read
      // surface answers 401, and the player reports that through its error path. The
      // next request tries again (`fetchedAt` is left as it was).
      .catch(() => undefined)
      .finally(() => {
        inFlight = null;
      });
    return inFlight;
  };

  return {
    prime: () => (now() - fetchedAt < TOKEN_REFRESH_MS ? Promise.resolve() : refresh()),
    forget: () => {
      generation += 1;
      token = null;
      fetchedAt = Number.NEGATIVE_INFINITY;
      inFlight = null;
    },
    authentication: {
      type: 'custom',
      headers: (url: string) => {
        const origin = options.origin ?? defaultOrigin();
        if (!isApiUrl(url, options.apiBaseUrl(), origin)) return { headers: {} };
        if (now() - fetchedAt >= TOKEN_REFRESH_MS) void refresh();
        const headers: Record<string, string> = { ...(options.extraApiHeaders ?? {}) };
        if (token) headers.Authorization = `Bearer ${token}`;
        return { headers };
      },
    },
  };
}

const originVerify = import.meta.env.VITE_ORIGIN_VERIFY_HEADER_VALUE;

/** This app's player authentication (one per page, like Omakase's own). */
export const apiAuthentication = createApiAuthentication({
  apiBaseUrl: () => getApiBaseUrl() ?? '/v1',
  getAccessToken: getApiAccessToken,
  extraApiHeaders: originVerify ? { 'X-Origin-Verify': originVerify } : undefined,
});

/** Fill the token cache before a load whose first requests go to the API. */
export function primeApiToken(): Promise<void> {
  return apiAuthentication.prime();
}

/** Drop the player's cached token: call wherever the session ends. */
export function forgetApiToken(): void {
  apiAuthentication.forget();
}
