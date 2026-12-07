/**
 * The poster frame and timebase for a search moment.
 *
 * A moment row carries `assetId`, `assetType` and `startMs` — enough to say WHICH
 * asset and WHERE, but not enough to draw a frame or to name a timecode. Both of
 * those are properties of the owning asset: the frame comes from its
 * `still/filmstrip` WebVTT, and the timecode needs its frame rate.
 *
 * ONE QUERY PER DISTINCT ASSET, NOT PER ROW. Fifteen Northwind moments from two
 * files are two asset reads and two VTT reads, because every hook here is keyed
 * by `assetId` through TanStack Query and shares its cache with the asset-detail
 * page. A page of moments from twenty different assets is twenty reads, which is
 * the honest cost of not having these facts on the segment document.
 *
 * THE CHEAPER SHAPE, RECORDED. Denormalising `thumbnail_path` and `frame_rate`
 * onto the segment projection would remove the fan-out entirely — the indexer
 * already copies `asset_title`, `asset_type` and `status` from the same facets
 * lookup, and adding fields to that mapping is additive, so `put_mapping`
 * converges without the conflict a `copy_to` change causes. It needs a reindex,
 * so it is deliberately not on this change's path; this hook is the version that
 * ships without one.
 */

import { useQueries, useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import { whenMediaSessionReady } from '@/shared/api/mediaSession';
import { resolveFilmstripUrl } from '@/shared/media/filmstripSource';
import {
  transformApiAsset,
  type BackendAssetResponse,
} from '@/features/assets/utils/transformAsset';
import { resolveAssetFrameRate } from '@/shared/utils/assetFrameRate';
import { cueAt, cueImageUrl, parseFilmstripVtt, type Filmstrip } from '@/shared/utils/filmstrip';
import type { FrameRate } from '@/shared/utils/timecode';

/**
 * Query keys.
 *
 * Deliberately NOT the asset-detail feature's keys. Sharing them would look like
 * a cache win and behave like a cache hazard: the detail page's asset query is
 * invalidated by detail-page mutations (crop, rename, version restore), and a
 * results page holding dozens of those keys would refetch on every one of them.
 */
export const momentPosterKeys = {
  all: ['moment-poster'] as const,
  asset: (assetId: string) => [...momentPosterKeys.all, 'asset', assetId] as const,
  filmstrip: (assetId: string) => [...momentPosterKeys.all, 'filmstrip', assetId] as const,
};

/**
 * The response wrapper. Declared locally, as `api/playback.ts` does for the same
 * reason: `@/shared/api` exports no shared `Envelope`, and inventing an export for
 * it would be a wider change than this needs.
 */
interface Envelope<T> {
  data: T;
}

/**
 * Resolve the asset's filmstrip VTT and parse it.
 *
 * Absence is NORMAL and cheap to express as `null`: only pipeline-transcoded
 * video has a filmstrip, so audio assets, images and anything ingested without a
 * transcode have none. `retry: false` because a 404 `REPRESENTATION_UNAVAILABLE`
 * is an answer, not a transient failure, and retrying it per card on a results
 * page is a small storm for no information.
 *
 * WAITS FOR THE MEDIA-SESSION COOKIE. The VTT is served from the unsigned
 * `/media/*` plane, which authorizes on a tenant cookie that `AppLayout` mints on
 * mount. A cold load races it: measured on ml-axa, one run drew every poster and
 * the next drew none, purely on whether the fetch or the mint landed first — the
 * loser getting `403 MissingKey`. The DOM repair path in `mediaSession.ts` heals
 * `<img>`, which re-requests on `error`; a `fetch` cannot be healed that way and a
 * cached rejection would keep the card blank for the rest of the session.
 */
function useFilmstrip(assetId: string | undefined, enabled: boolean) {
  return useQuery({ ...filmstripQuery(assetId ?? ''), enabled: Boolean(assetId) && enabled });
}

/**
 * The query for one asset's filmstrip.
 *
 * ONE definition, used by the per-card hook, the page-level prefetch and
 * {@link useFrameAtResolver} — the same reason {@link owningAssetQuery} is a factory. A
 * second copy of the resolve-then-fetch-then-parse chain is a second place for the cookie
 * race and the VTT-format guard to drift.
 */
function filmstripQuery(assetId: string) {
  return {
    queryKey: momentPosterKeys.filmstrip(assetId),
    enabled: Boolean(assetId),
    // One retry, for the cookie race only. A missing filmstrip resolves to `null`
    // without throwing, so it never reaches this and never retries.
    retry: 1,
    retryDelay: 1000,
    // A filmstrip is immutable for a representation version; only a new transcode
    // replaces it, and that arrives as a new asset read.
    staleTime: ASSET_STALE_TIME_MS,
    queryFn: async (): Promise<Filmstrip | null> => {
      const url = await resolveFilmstripUrl(assetId);
      if (!url) return null;
      // Bounded — resolves anyway if no mint is coming, so this can never hang.
      await whenMediaSessionReady();
      const response = await fetch(url, { credentials: 'include' });
      // Thrown, not swallowed: a 403 here is the cookie race, and throwing lets
      // the one retry below take another run at it. `null` would be cached as
      // "this asset has no filmstrip", which is a different and wrong answer.
      if (response.status === 403) {
        throw new Error(`filmstrip forbidden (${response.status}) — media cookie not ready`);
      }
      if (!response.ok) return null;
      return parseFilmstripVtt(await response.text(), url);
    },
  };
}

/** How long an asset read stays fresh. A frame rate does not change. */
const ASSET_STALE_TIME_MS = 30 * 60 * 1000;

/**
 * The query for one owning asset, read only for its technical facts (frame rate).
 *
 * ONE definition, used by both the per-card hook and the page-level prefetch.
 * They were two copies of the same `queryFn` and key, which is a drift hazard for
 * no benefit: if they ever disagreed the prefetch would warm a key nothing reads,
 * and the fan-out this exists to prevent would come back silently.
 *
 * The asset's title and status DO change, but the moment row already carries
 * denormalised copies of those and this deliberately does not read them.
 */
function owningAssetQuery(assetId: string) {
  return {
    queryKey: momentPosterKeys.asset(assetId),
    staleTime: ASSET_STALE_TIME_MS,
    queryFn: async () => {
      const response = await api.get<Envelope<BackendAssetResponse>>(
        `assets/${encodeURIComponent(assetId)}`
      );
      return transformApiAsset(response.data);
    },
  };
}

function useOwningAsset(assetId: string | undefined, enabled: boolean) {
  return useQuery({
    ...owningAssetQuery(assetId ?? ''),
    enabled: Boolean(assetId) && enabled,
  });
}

export interface MomentPoster {
  /**
   * URL of the image to draw: the filmstrip frame at the moment when the asset has a
   * filmstrip, else the owning asset's own thumbnail (a live source's derived hour has a
   * poster but no filmstrip, so without this its moments drew a blank card).
   */
  imageUrl?: string;
  /**
   * The filmstrip WebVTT's own URL.
   *
   * Returned so the card can hand the SAME track to the player as its hover-scrub
   * source. The request is already made and cached for the poster, so the player's
   * progress-bar previews cost nothing extra.
   */
  filmstripUrl?: string;
  /**
   * Playable proxy URL for the OWNING asset, for inline playback from this moment.
   *
   * Comes off the asset read this hook already performs — `transformApiAsset`
   * derives it from the `proxy/viewing` representation as an unsigned
   * `/media/proxy/*` path — so the play affordance costs no additional request.
   * A segment has no media of its own; playing a moment IS playing the asset
   * seeked to its in point.
   */
  mediaUrl?: string;
  /**
   * The start of the cue the frame came from.
   *
   * Present so a caller can label the frame it ACTUALLY rendered. Cues are one
   * second apart, so this is up to half a second from the moment's own start —
   * showing the segment's time next to a different frame's image is the quiet
   * lie this field exists to prevent.
   */
  frameAtMs?: number;
  /** The owning asset's timebase, or `undefined` for audio and unprobed video. */
  frameRate?: FrameRate;
  /** True while either underlying read is in flight. */
  isLoading: boolean;
}

/**
 * Poster frame + timebase for one moment.
 *
 * `enabled` exists so a virtualized grid can ask only for the rows it has
 * mounted: a page of 24 cards should not resolve filmstrips for 200 rows the
 * user has not scrolled to.
 */
export function useMomentPoster(
  assetId: string | undefined,
  positionMs: number | null | undefined,
  options: { enabled?: boolean } = {}
): MomentPoster {
  const enabled = options.enabled ?? true;
  const filmstrip = useFilmstrip(assetId, enabled);
  const asset = useOwningAsset(assetId, enabled);

  const cue = filmstrip.data && positionMs != null ? cueAt(filmstrip.data, positionMs) : undefined;
  const frameUrl = cue && filmstrip.data ? cueImageUrl(filmstrip.data, cue) : undefined;

  return {
    // `frameAtMs` stays tied to the frame: a fallback thumbnail is not "the frame at" anything.
    imageUrl: frameUrl ?? asset.data?.thumbnailUrl,
    filmstripUrl: filmstrip.data?.baseUrl,
    frameAtMs: cue?.startMs,
    mediaUrl: asset.data?.url,
    frameRate: resolveAssetFrameRate(asset.data),
    isLoading: filmstrip.isLoading || asset.isLoading,
  };
}

/**
 * Prefetch the per-asset reads for a page of moments.
 *
 * Called with the DISTINCT asset ids on the page so the fan-out is per asset
 * rather than per row — the whole reason this is separate from
 * {@link useMomentPoster}.
 */
export function useMomentPosterPrefetch(assetIds: string[]) {
  useQueries({ queries: assetIds.map(owningAssetQuery) });
}

/**
 * A SYNCHRONOUS "which frame is at this position" for a whole page.
 *
 * {@link useMomentPoster} is a hook, so a grid cannot call it per row — and a presentational
 * card must not call it at all: the entity card is deliberately renderable without a
 * `QueryClient` (its `identity` is passed in for exactly that reason), so the read has to
 * happen in the surface that owns the page and the answer handed down.
 *
 * Same shape as `useEntityIdentityResolver`: ONE read per distinct asset for the whole
 * page, then a pure function every row can call. Twelve interview cards out of one
 * programme are one filmstrip read, not twelve.
 *
 * Returns `undefined` for an asset with no filmstrip, a position the track does not reach,
 * or a read still in flight — all of which mean "use the thumbnail you already have".
 */
export function useFrameAtResolver(
  assetIds: readonly string[]
): (
  assetId: string | null | undefined,
  positionMs: number | null | undefined
) => string | undefined {
  const distinct = [...new Set(assetIds.filter(Boolean))].sort();
  const results = useQueries({ queries: distinct.map(filmstripQuery) });
  const byAsset = new Map<string, Filmstrip | null>();
  distinct.forEach((assetId, index) => {
    byAsset.set(assetId, (results[index]?.data as Filmstrip | null | undefined) ?? null);
  });
  return (assetId, positionMs) => {
    if (!assetId || positionMs == null) return undefined;
    const filmstrip = byAsset.get(assetId);
    if (!filmstrip) return undefined;
    const cue = cueAt(filmstrip, positionMs);
    return cue ? cueImageUrl(filmstrip, cue) : undefined;
  };
}
