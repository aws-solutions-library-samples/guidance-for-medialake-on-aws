/**
 * Asset playback-URL resolution.
 *
 * The asset-detail read (`GET /assets/{id}`) returns representation Locations as
 * raw `s3://…` URIs, which are not playable. To get a playable URL we resolve
 * the asset by purpose (`POST /assets/{id}/resolve`), which performs delivery-
 * plane selection:
 *
 * - **managed** bytes (the Derived bucket, `delivery === "cloudfront"`) → a bare
 *   `/media/{kind}/{key}` CloudFront URL. It is gated by the tenant media cookie,
 *   which only flows when the SPA is served from the same CloudFront domain. So
 *   we exchange it for a short-lived **signed URL** (`POST /media/sign-url`) whose
 *   policy/signature ride in the query string and therefore work cross-origin too
 *   (e.g. the local dev server).
 * - **connector** bytes (`delivery === "presigned"`) → already a presigned S3 URL.
 *
 * Connector exclusion: we resolve the `proxy/viewing` purpose, so the connector
 * source-original is never served as the viewer — only managed proxies are.
 */

import { useQuery } from '@tanstack/react-query';
import { api, ApiError, getApiBaseUrl } from '@/shared/api';
import { resolveApiUrl } from '@/shared/player/apiAuthentication';
import type { TamsLoad } from '@/shared/player';
import { assetDetailKeys } from './keys';
import { LIVE_SOURCE_FALLBACK_POLL_MS } from '../utils/liveSource';

const VIEWING_PROXY = 'proxy/viewing';

/**
 * In local development, rewrite a managed `/media/*` CloudFront URL to a
 * **same-origin** URL so the Vite dev server proxies it (see `VITE_DEV_MEDIA_TARGET`
 * in `vite.config.ts`).
 *
 * Why: the signed CloudFront URL is cross-origin to the dev server, and Omakase
 * v1.0's MP4 engine demuxes the file in-browser via `fetch()` in CORS mode. The
 * signed `/media` behavior serves the bytes fine (native `<video>` plays them),
 * but the cross-origin CORS-mode `fetch()` fails in dev. Routing `/media` through
 * the dev-server proxy makes the demuxer fetch same-origin, sidestepping CORS.
 * In production the SPA and `/media/*` share one CloudFront domain (already
 * same-origin), so this rewrite is a no-op outside dev.
 */
function toDevMediaProxyUrl(url: string): string {
  if (!import.meta.env.DEV || !import.meta.env.VITE_DEV_MEDIA_TARGET) return url;
  try {
    const u = new URL(url);
    if (u.pathname.startsWith('/media/')) {
      return window.location.origin + u.pathname + u.search;
    }
  } catch {
    // Not an absolute URL — leave as-is.
  }
  return url;
}

/**
 * Rewrite a bare managed `/media/*` CloudFront URL to a **same-origin** URL when
 * the app can reach it that way, so it loads under the tenant media-session cookie
 * (`useMediaSession` → `POST /media/access-session`) WITHOUT the extra
 * `POST /media/sign-url` round trip.
 *
 * Why this is the fast path — and why signing existed at all:
 * - Thumbnails, posters, DZI tiles and hover proxies already load `/media/*`
 *   same-origin with the media-session cookie and never sign. Managed video is the
 *   same bytes on the same distribution; the only reason it used the per-URL
 *   `sign-url` exchange was to work CROSS-origin (the local dev server, or an app
 *   origin distinct from the media domain), because a cookie does not flow
 *   cross-origin and Omakase v1's MP4 demuxer fetches in CORS mode.
 * - In **production** the SPA and `/media/*` share one CloudFront domain, so the
 *   media host already equals the app origin → same-origin, cookie flows, no CORS.
 * - In **dev** the Vite server proxies `/media` (`VITE_DEV_MEDIA_TARGET`), so a
 *   relative `/media/...` path is same-origin too.
 *
 * Returns an **absolute** same-origin URL when the media host matches the current
 * origin, or when the dev `/media` proxy is configured; otherwise returns
 * `null` so the caller falls back to `POST /media/sign-url` (genuinely cross-origin).
 *
 * ## Absolute, not a bare path — this is load-bearing
 *
 * This used to return `pathname + search`, and a relative URL breaks a consumer that
 * PARSES it rather than just fetching it. Omakase's format detection runs
 * `new URL(url).pathname` to read the file extension; on a relative URL that throws, it
 * logs `Failed to parse URL /media/proxy/…`, and — the part that actually hurt — it
 * returns NO format candidates at all. Its remaining probes are a HEAD request and a
 * metadata read, so if either of those also fails the player ends up with no resolved
 * format, cannot pick an engine, and renders black.
 *
 * With an absolute URL the extension probe resolves `.mp4` to `[MP4, MP4_AUDIO]`, which
 * is the candidate list the library falls back on when the later probes fail — so a
 * failing HEAD degrades to "video/mp4" instead of to a black player.
 *
 * Same origin either way, so the request, the cookie and the cache key are unchanged.
 * `window.location.origin` rather than the resolved URL's own origin, because the dev
 * branch below deliberately re-homes the media host onto the dev server.
 */
function toSameOriginMediaUrl(url: string): string | null {
  try {
    const u = new URL(url, window.location.origin);
    if (!u.pathname.startsWith('/media/')) return null;

    // Already same-origin as the app (production: shared CloudFront domain).
    if (u.origin === window.location.origin) {
      return window.location.origin + u.pathname + u.search;
    }

    // Dev: the Vite server proxies `/media` back to the media origin, so this origin
    // serves the bytes and the cookie/proxy handles auth.
    if (import.meta.env.DEV && import.meta.env.VITE_DEV_MEDIA_TARGET) {
      return window.location.origin + u.pathname + u.search;
    }
  } catch {
    // Not a parseable URL — leave the signing fallback to handle it.
  }
  return null;
}

interface ResolveLocation {
  signedUrl?: string;
  // Backend snake_case fallback, in case the wire shape isn't camelCased.
  signed_url?: string;
  delivery?: 'cloudfront' | 'presigned' | string;
  uri?: string;
}

interface ResolveComponent {
  component_id?: string;
  componentId?: string;
  format?: string;
  location?: ResolveLocation;
}

interface ResolveData {
  /** The purpose of the representation that won. */
  purpose?: string;
  representationId?: string;
  // Backend snake_case fallback, in case the wire shape isn't camelCased.
  representation_id?: string;
  /**
   * The resolved representation's components. ALWAYS a list — length 1 for a
   * single file — so a caller never branches on structure. The entry point is
   * named by `primaryComponentId` rather than being positional.
   */
  components?: ResolveComponent[];
  primaryComponentId?: string;
  primary_component_id?: string;
  /** A live-source asset's playback descriptor; absent for file-backed assets. */
  playback?: ResolvePlaybackDescriptor;
}

/** `data.playback` on a live-source asset's resolve. */
interface ResolvePlaybackDescriptor {
  kind?: string;
  live?: boolean;
  /** API-base-relative, no leading slash: `media/tams/{assetId}/sources/{sourceRef}`. */
  url?: string;
  /** The TAMS timestamp the asset's own time 0 sits at. */
  origin?: string;
  /** What plays, in TAMS notation: closed on demand, open-ended start-over live. */
  timerange?: string;
  /** A sliding live window's length, when there is no `timerange`. */
  windowSeconds?: number;
}

interface Envelope<T> {
  data: T;
}

/** A resolved, playable representation: the signed URL + its file format. */
export interface ResolvedPlayback {
  /** Playable (signed / presigned) URL — empty string when nothing resolved. */
  url: string;
  /**
   * The resolved component's file format (e.g. "webp", "pdf", "mp4"),
   * lower-cased. Lets the player layer pick a viewer by what the proxy
   * actually IS — e.g. a `document` asset's viewing_proxy may be a rendered
   * webp preview (PDF source) or a converted PDF (office source).
   */
  format: string;
  /** The representation the resolver picked (▶ In player pill). Empty for a
   * live-source asset played from its store (nothing of its own to name). */
  representationId: string;
  /** `true` when `url` is a live-source asset still on air. */
  live?: boolean;
  /**
   * Set when `url` is a live-source asset's TAMS source (`format: "tams"`): load it with
   * `useOmakasePlayer({ tams })`. See {@link SourcePlayback}.
   */
  source?: SourcePlayback;
  /**
   * The underlying `s3://` location, when the resolver reported one.
   *
   * Some consumers cannot use the signed URL at all: Bedrock-hosted models read
   * media from S3 (`mediaSource.s3Location`) rather than fetching over HTTP, so
   * they need the raw URI alongside it.
   */
  s3Uri?: string;
}

/**
 * The entry-point component of a resolved representation.
 *
 * Named by `primaryComponentId` rather than taken positionally: a multi-component
 * representation (a package, an image sequence) has no meaningful "first", and
 * reading `[0]` is how a caller ends up processing an arbitrary track.
 */
function primaryComponent(data: ResolveData | undefined): ResolveComponent | undefined {
  const components = data?.components ?? [];
  if (components.length === 0) return undefined;
  const primaryId = data?.primaryComponentId ?? data?.primary_component_id;
  if (!primaryId) return components[0];
  return components.find((c) => (c.component_id ?? c.componentId) === primaryId) ?? components[0];
}

/**
 * Resolve an asset to a playable URL + format for the given purpose.
 *
 * Returns `{ url: '', format: '' }` when the resolve yields no Location URL.
 *
 * The request sends `accepts` — an ORDERED preference list — not a single
 * `purpose`. The Asset Service standardised on `accepts` and rejects `purpose`
 * outright with `400 "accepts: Field required"`, which is what left every asset
 * detail page showing "Failed to load image" with a `VALIDATION_ERROR` in the
 * console. The response shape moved in the same change, from a single top-level
 * `location`/`component` to `components[]` + `primaryComponentId`, so fixing only
 * the request would have turned the 400 into a silent empty URL.
 */
/** What a caller of {@link resolvePlayback} can play. */
export interface ResolvePlaybackOptions {
  /**
   * The caller can load a live-source asset as TAMS (`useOmakasePlayer({ tams })`).
   * Only then does the viewing-proxy resolve also accept `source/original`, so a
   * live-source asset answers its TAMS descriptor in the same call instead of a 404 for
   * a proxy it will never have. Every other caller (review panes, the editor, the
   * pipeline preview) keeps the proxy-only resolve and its 404: a TAMS source URL
   * handed to a file player would only fail later and less clearly.
   */
  tams?: boolean;
  /** An exact representation version to play instead of the current one. */
  pinned?: { representationId: string; versionId: string };
}

export async function resolvePlayback(
  assetId: string,
  purpose: string = VIEWING_PROXY,
  { tams = false, pinned }: ResolvePlaybackOptions = {}
): Promise<ResolvedPlayback> {
  // An original that wins for want of a proxy is still "no proxy" (see below).
  const accepts = tams && purpose === VIEWING_PROXY ? [...SOURCE_PLAYBACK_ACCEPTS] : [purpose];
  const resolved = await api.post<Envelope<ResolveData>>(`assets/${assetId}/resolve`, {
    accepts,
    // An exact representation version: the server signs that version's S3 object
    // so an older version plays its own bytes.
    ...(pinned
      ? {
          constraints: {
            representationId: pinned.representationId,
            representationVersionId: pinned.versionId,
          },
        }
      : {}),
  });
  const source = tams ? sourcePlaybackOf(resolved.data?.playback) : null;
  if (source) {
    return { url: source.url, format: 'tams', representationId: '', live: source.live, source };
  }
  const won = resolved.data?.purpose;
  if (purpose === VIEWING_PROXY && won && won !== VIEWING_PROXY) {
    // An original won only because no proxy exists: exactly the answer a proxy-only
    // resolve gave, so every caller keeps handling "no proxy yet" the way it did.
    throw new ApiError({
      status: 404,
      error: {
        code: 'REPRESENTATION_UNAVAILABLE',
        message: `Asset ${assetId} has no ${VIEWING_PROXY} representation`,
        correlationId: 'client',
        timestamp: new Date().toISOString(),
      },
    });
  }
  const component = primaryComponent(resolved.data);
  const location = component?.location;
  const format = (component?.format ?? '').toLowerCase();
  const representationId =
    resolved.data?.representationId ?? resolved.data?.representation_id ?? '';
  const bareUrl = location?.signedUrl ?? location?.signed_url ?? '';
  const s3Uri = location?.uri?.startsWith('s3://') ? location.uri : undefined;
  if (!bareUrl) return { url: '', format, representationId, s3Uri };

  // Managed (CloudFront) bytes.
  if (location?.delivery === 'cloudfront') {
    // Fast path: load the bare `/media/*` URL SAME-ORIGIN under the tenant
    // media-session cookie — no second API call. This is how thumbnails/posters
    // already load, and it removes the serial `POST /media/sign-url` hop that
    // dominated time-to-first-frame for managed video. See `toSameOriginMediaUrl`.
    const sameOrigin = toSameOriginMediaUrl(bareUrl);
    if (sameOrigin) {
      return { url: sameOrigin, format, representationId, s3Uri };
    }

    // Fallback: genuinely cross-origin (media domain != app origin, no dev proxy).
    // A cookie cannot flow cross-origin, so exchange the bare URL for a signed one
    // whose policy/signature ride in the query string.
    const signed = await api.post<Envelope<{ url: string }>>('media/sign-url', { url: bareUrl });
    return {
      url: toDevMediaProxyUrl(signed.data?.url ?? bareUrl),
      format,
      representationId,
      s3Uri,
    };
  }

  // Presigned (connector) URLs are already playable.
  return { url: bareUrl, format, representationId, s3Uri };
}

/**
 * Resolve an asset to a playable URL for the given purpose.
 *
 * Returns an empty string when the resolve yields no Location URL.
 */
export async function resolvePlaybackUrl(
  assetId: string,
  purpose: string = VIEWING_PROXY
): Promise<string> {
  return (await resolvePlayback(assetId, purpose)).url;
}

/**
 * Resolve + sign an asset's `proxy/viewing` (URL + format), cached per asset.
 */
export function useAssetPlayback(
  assetId: string | undefined,
  purpose: string = VIEWING_PROXY,
  options: ResolvePlaybackOptions = {}
) {
  return useQuery({
    // A TAMS-capable resolve is a different question with a different answer for a
    // live-source asset, so it has its own cache entry.
    queryKey: assetDetailKeys.playback(assetId ?? '', options.tams ? `${purpose}+tams` : purpose),
    queryFn: () => resolvePlayback(assetId as string, purpose, options),
    enabled: Boolean(assetId),
    // Signed-URL TTL is ~1h; refetch well before it expires.
    staleTime: 30 * 60 * 1000,
    retry: 1,
  });
}

const SCRUB_FILMSTRIP = 'still/filmstrip';

/**
 * Resolve an asset's `still/filmstrip` representation into a WebVTT thumbnail
 * track URL for progress-bar hover scrub previews.
 *
 * Most assets have no scrub filmstrip (only pipeline-transcoded video does),
 * so absence is NORMAL: any resolve failure — 404 REPRESENTATION_UNAVAILABLE
 * included — quietly yields `''` and the player simply shows no previews.
 * The resolved primary component must actually be the WebVTT index
 * (`format === "vtt"`); a bare frame-sequence component is not a track the
 * player can consume, so it also yields `''`.
 */
export function useScrubThumbnailUrl(assetId: string | undefined) {
  return useQuery({
    queryKey: assetDetailKeys.playback(assetId ?? '', SCRUB_FILMSTRIP),
    queryFn: async (): Promise<string> => {
      try {
        const playback = await resolvePlayback(assetId as string, SCRUB_FILMSTRIP);
        return playback.format === 'vtt' ? playback.url : '';
      } catch {
        return '';
      }
    },
    enabled: Boolean(assetId),
    // Signed-URL TTL is ~1h; refetch well before it expires.
    staleTime: 30 * 60 * 1000,
    retry: false,
  });
}

/**
 * Resolve + sign an asset's `proxy/viewing` into a playable URL, cached per asset.
 */
export function useAssetPlaybackUrl(assetId: string | undefined, purpose: string = VIEWING_PROXY) {
  return useQuery({
    queryKey: assetDetailKeys.playback(assetId ?? '', purpose),
    queryFn: () => resolvePlayback(assetId as string, purpose),
    enabled: Boolean(assetId),
    // Signed-URL TTL is ~1h; refetch well before it expires.
    staleTime: 30 * 60 * 1000,
    retry: 1,
    // Shares the cache entry with useAssetPlayback; expose just the URL.
    select: (playback: ResolvedPlayback) => playback.url,
  });
}

/**
 * Sign a derived-bucket object KEY into a displayable URL.
 *
 * The counterpart to {@link resolvePlayback} for bytes that are not a registered
 * representation. A face crop and a review evidence crop are
 * published by a pipeline node to `tenants/{tenant}/faces/…`; there is no Location row to
 * resolve, so there is no URL to hand to `media/sign-url`'s original form — only a key.
 *
 * The route builds the host and the `/media/{kind}` prefix itself and applies the same
 * tenant scoping, so this is narrower than the URL form rather than wider: the caller
 * chooses neither the domain nor the path prefix.
 *
 * Returns `''` on any failure. A crop whose retention window has passed is a normal
 * outcome — the retention rules exist precisely to remove them — and a broken image is a better
 * answer than an error card over a review the reviewer can still decide.
 */
export async function signMediaKey(
  key: string,
  kind: 'thumb' | 'proxy' = 'thumb'
): Promise<string> {
  if (!key) return '';
  try {
    const signed = await api.post<Envelope<{ url: string }>>('media/sign-url', { key, kind });
    return toDevMediaProxyUrl(signed.data?.url ?? '');
  } catch {
    return '';
  }
}

/**
 * The object key inside a managed `s3://bucket/key` location, or `''`.
 *
 * The asset tree reports locations as raw `s3://` URIs, and `media/sign-url`'s key form
 * wants the key alone — it builds the host and the `/media/{kind}` prefix itself, which is
 * what makes the key form narrower than handing it a URL.
 */
export function managedObjectKey(uri: string | undefined | null): string {
  if (!uri || !uri.startsWith('s3://')) return '';
  const withoutScheme = uri.slice('s3://'.length);
  const firstSlash = withoutScheme.indexOf('/');
  return firstSlash === -1 ? '' : withoutScheme.slice(firstSlash + 1);
}

/**
 * Signed, playable URL for ONE managed representation location.
 *
 * Distinct from {@link useAssetPlayback}, which resolves the asset by PURPOSE and so can
 * only ever hand back the viewing proxy. Playing a specific file — a separated stem, the
 * analysis master — needs the location the reader actually picked: purpose is not unique
 * (an asset can carry sixteen `stem_vocals` representations), so re-resolving by purpose
 * would play an arbitrary one of them.
 *
 * Only managed bytes can be signed. A connector location lives in a bucket the media
 * distribution does not serve, so it yields `''` and the caller shows nothing rather than a
 * link that 403s.
 */
/**
 * A playable URL for one exact representation version.
 *
 * The version's bytes may live in a customer bucket under an older S3 object version,
 * which only a resolve can sign, so this goes through `POST /assets/{id}/resolve` with
 * `representationId` + `representationVersionId` rather than the managed-key signer.
 */
export function useVersionPlaybackUrl(
  assetId: string | undefined,
  purpose: string | undefined,
  representationId: string | undefined,
  versionId: string | undefined
) {
  return useQuery({
    queryKey: [
      ...assetDetailKeys.playback(assetId ?? '', purpose ?? ''),
      'version',
      representationId ?? '',
      versionId ?? '',
    ],
    queryFn: async () =>
      (
        await resolvePlayback(assetId as string, purpose as string, {
          pinned: {
            representationId: representationId as string,
            versionId: versionId as string,
          },
        })
      ).url,
    enabled: Boolean(assetId && purpose && representationId && versionId),
    staleTime: 30 * 60 * 1000,
    retry: 1,
  });
}

export function useSignedLocationUrl(uri: string | undefined | null) {
  const key = managedObjectKey(uri);
  return useQuery({
    queryKey: ['media', 'sign-key', 'proxy', key],
    queryFn: () => signMediaKey(key, 'proxy'),
    enabled: Boolean(key),
    // Well inside the ~1h signature TTL, so a long listening session refreshes before the
    // URL starts 403ing mid-playback.
    staleTime: 30 * 60 * 1000,
    retry: 1,
  });
}

/**
 * Signed URL for one derived-bucket key, cached per key.
 *
 * `staleTime` is well inside the ~1h signature TTL so a long-lived panel refreshes before
 * its images start 403ing.
 */
export function useSignedMediaKey(key: string | undefined, kind: 'thumb' | 'proxy' = 'thumb') {
  return useQuery({
    queryKey: ['media', 'sign-key', kind, key ?? ''],
    queryFn: () => signMediaKey(key as string, kind),
    enabled: Boolean(key),
    staleTime: 30 * 60 * 1000,
    retry: false,
  });
}

// Live-source playback (TAMS)

/**
 * What a viewer resolve accepts. A live-source asset has ONE representation,
 * `source/original` (the store's media), so asking for `proxy/viewing` alone is a 404;
 * the viewing proxy stays first so every other asset still gets its proxy.
 */
export const SOURCE_PLAYBACK_ACCEPTS = [VIEWING_PROXY, 'source/original'] as const;

/**
 * A live-source asset's playable stream: its TAMS source on the API, and what of it to
 * play. Hand `url` + `load` to `useOmakasePlayer({ url, tams: load })`.
 */
export interface SourcePlayback {
  kind: 'tams';
  /** `true` while the asset is on air. */
  live: boolean;
  /** Absolute source URL, resolved against the API base the app calls. */
  url: string;
  /** What the player loads: a range, or a sliding window's length. */
  load: TamsLoad;
  /**
   * Flow time, in seconds, of the asset's own time 0, or `null` when not known yet.
   * Asset time (a moment's `startMs`, a lane's segments) plus this is flow time; Omakase
   * reports the flow time of media time 0 (`tamsMetadata.mediaStartTime`).
   */
  originSeconds: number | null;
}

/**
 * A TAMS timestamp (`"<s>:<ns>"`) as seconds.
 *
 * The part after the colon is a COUNT of nanoseconds, as TAMS defines it and as
 * {@link toTamsTimestamp} and the API write it: `"10:5"` is 10 s and 5 ns, and
 * `"10:6000000"` is 10.006 s. It used to be read as a decimal fraction (`"10:5"` as
 * 10.5 s), which agrees with the count only for nine digits, so an origin whose
 * nanoseconds are under a tenth of a second placed every moment up to a second late.
 * The sign is the text's: `"-0:5"` is 5 ns before zero.
 */
export function tamsSeconds(timestamp: string | undefined): number | null {
  const match = /^(-?)(\d+):(\d{1,9})$/.exec(timestamp ?? '');
  if (!match) return null;
  const magnitude = Number(match[2]) + Number(match[3]) / 1e9;
  return match[1] ? -magnitude : magnitude;
}

/** Seconds as a TAMS timestamp. */
export function toTamsTimestamp(seconds: number): string {
  const whole = Math.floor(seconds);
  const nanos = Math.min(999_999_999, Math.round((seconds - whole) * 1e9));
  return `${whole}:${nanos}`;
}

function sourcePlaybackOf(
  descriptor: ResolvePlaybackDescriptor | undefined
): SourcePlayback | null {
  if (descriptor?.kind !== 'tams' || !descriptor.url) return null;
  const load: TamsLoad = descriptor.timerange
    ? { timerange: descriptor.timerange }
    : { duration: descriptor.windowSeconds };
  return {
    kind: 'tams',
    live: Boolean(descriptor.live),
    url: resolveApiUrl(descriptor.url, getApiBaseUrl() ?? '/v1'),
    load,
    originSeconds: tamsSeconds(descriptor.origin),
  };
}

/**
 * Resolve a live-source asset to its TAMS descriptor (`data.playback`), or `null` when
 * the resolve carries none (nothing playable yet).
 *
 * `url` comes back relative to the API base, because the read surface is API routes that
 * need the viewer's token; it is resolved here against the same base the API client uses
 * (`/v1` same-origin, or `VITE_API_BASE_URL`).
 */
export async function resolveSourcePlayback(assetId: string): Promise<SourcePlayback | null> {
  const resolved = await api.post<Envelope<ResolveData>>(`assets/${assetId}/resolve`, {
    accepts: [...SOURCE_PLAYBACK_ACCEPTS],
  });
  return sourcePlaybackOf(resolved.data?.playback);
}

/**
 * The query behind {@link useSourcePlayback}, so the asset route's loader can start the
 * resolve before the page renders and the player's hook finds it in the cache (same key,
 * same fetcher).
 */
export function sourcePlaybackQuery(assetId: string, phase: 'live' | 'complete') {
  return {
    queryKey: assetDetailKeys.playback(assetId, `source-tams:${phase}`),
    queryFn: () => resolveSourcePlayback(assetId),
    staleTime: Infinity,
  };
}

/**
 * The TAMS descriptor of a live-source asset, cached per asset AND per phase.
 *
 * `phase` is part of the key on purpose: while the asset is on air the resolve answers a
 * live load (a sliding window, or start-over), once it is complete an on-demand range. A
 * change of phase — complete, or reopened by new media — is therefore a new query, which
 * is what makes the player re-resolve and reload. Within a phase the descriptor is
 * stable (no signature in it), so it is not refetched.
 */
export function useSourcePlayback(
  assetId: string | undefined,
  phase: 'live' | 'complete',
  { enabled = true }: { enabled?: boolean } = {}
) {
  return useQuery({
    ...sourcePlaybackQuery(assetId ?? '', phase),
    queryFn: () => resolveSourcePlayback(assetId as string),
    enabled: Boolean(assetId) && enabled,
    retry: 1,
    // Nothing playable yet (registered, not yet observed): ask again until there is.
    refetchInterval: (query) => (query.state.data === null ? LIVE_SOURCE_FALLBACK_POLL_MS : false),
    // While the next phase resolves, keep answering the descriptor in hand — the same
    // asset's — so the player keeps playing instead of dropping to an empty source.
    placeholderData: (previous, previousQuery) =>
      assetId && previousQuery?.queryKey.includes(assetId) ? previous : undefined,
  });
}
