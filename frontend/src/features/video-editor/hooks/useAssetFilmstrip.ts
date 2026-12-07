/**
 * useAssetFilmstrip
 *
 * Resolves an asset's pre-extracted `still/filmstrip` WebVTT thumbnail track (the
 * one the pipeline writes to the Derived bucket alongside its JPEG frames) and
 * parses it into a {@link Filmstrip}. The editor timeline uses this to draw clip
 * thumbnails from those existing frames instead of decoding the proxy in the
 * browser — falling back to on-the-fly capture only when an asset has no
 * filmstrip (e.g. it was never pipeline-transcoded).
 *
 * This reuses the exact machinery the asset-detail player and search cards
 * already rely on:
 * - `useScrubThumbnailUrl` resolves the VTT URL (or '' when the asset has none),
 * - `whenMediaSessionReady` avoids the cold-load cookie race on the `/media/*`
 *   plane (mirrors `features/search/api/momentPoster.ts`),
 * - `parseFilmstripVtt` / `cueAt` / `cueImageUrl` are the shared VTT utilities.
 *
 * One fetch per distinct asset: the parse query is keyed by the VTT URL and
 * shared across every clip of the same asset via TanStack Query.
 */

import { useQuery } from '@tanstack/react-query';
import { whenMediaSessionReady } from '@/shared/api/mediaSession';
import { useScrubThumbnailUrl } from '@/features/asset-detail/api/playback';
import { cueAt, cueImageUrl, parseFilmstripVtt, type Filmstrip } from '@/shared/utils/filmstrip';

/** A filmstrip is immutable for a representation version; cache it generously. */
const FILMSTRIP_STALE_MS = 30 * 60 * 1000;

/** Frame aspect ratio assumed until (or unless) a real frame can be measured. */
export const DEFAULT_FRAME_ASPECT = 16 / 9;

export interface AssetFilmstrip {
  /** The parsed thumbnail track, when the asset has one and it loaded. */
  filmstrip?: Filmstrip;
  /**
   * Width/height ratio of the filmstrip's frames, measured from the first frame
   * image so tiles can be sized to show the WHOLE frame (no cropping) at the
   * timeline's fixed track height. {@link DEFAULT_FRAME_ASPECT} until measured.
   */
  aspect: number;
  /**
   * True once we KNOW the asset will yield no usable filmstrip — the resolver
   * reported none, or the VTT fetch/parse produced nothing. Lets the caller
   * fall back to on-the-fly capture without flickering while the track is still
   * resolving (during which this stays false).
   */
  noFilmstrip: boolean;
}

/** One drawn tile of a clip's filmstrip strip. */
export interface FilmstripTile {
  /** Offset from the clip's left edge, px. */
  leftPx: number;
  /** Tile width, px. */
  widthPx: number;
  /** Absolute URL of the frame to draw. */
  url: string;
}

/**
 * Plan the thumbnail tiles for one clip at the current zoom.
 *
 * The strip is anchored to the filmstrip's own 1-second cadence:
 *
 * - **Zoomed in** (one source second spans at least one full tile width): one
 *   tile per source second, aligned to the second boundaries and covering that
 *   second's exact span. When the span is wider than the frame, the renderer
 *   repeats the same frame side-by-side to fill it (CSS `repeat-x`) — "one
 *   second, same thumbnail, copied".
 * - **Zoomed out** (a second is narrower than a tile): full-width tiles laid
 *   side by side, each showing the frame nearest its centre time — every Nth
 *   second, so frames stay fully visible instead of shrinking into slivers.
 *
 * `tileHeightPx * aspect` is the natural on-screen width of one whole frame at
 * the track's fixed height; tiles never render a frame narrower than that, so
 * a frame is always fully in frame (the last tile may be clipped by the clip's
 * own edge, as in any NLE).
 *
 * Pure and side-effect free so it is trivially testable.
 */
export function planFilmstripTiles(options: {
  filmstrip: Filmstrip;
  /** The clip's consumed source range, ms. */
  sourceInMs: number;
  sourceOutMs: number;
  /** The clip's rendered width at the current zoom, px. */
  clipWidthPx: number;
  /** The strip's fixed height (the clip's inner height), px. */
  tileHeightPx: number;
  /** Frame width/height ratio (see {@link AssetFilmstrip.aspect}). */
  aspect: number;
}): FilmstripTile[] {
  const { filmstrip, sourceInMs, sourceOutMs, clipWidthPx, tileHeightPx, aspect } = options;
  const sourceSpanMs = sourceOutMs - sourceInMs;
  if (filmstrip.cues.length === 0 || sourceSpanMs <= 0 || clipWidthPx <= 0) return [];

  const pxPerSourceMs = clipWidthPx / sourceSpanMs;
  const tileWidthPx = tileHeightPx * aspect;
  const secondSpanPx = 1000 * pxPerSourceMs;
  const tiles: FilmstripTile[] = [];

  if (secondSpanPx >= tileWidthPx) {
    // Zoomed in: one tile per source second, aligned to second boundaries.
    const firstSecond = Math.floor(sourceInMs / 1000);
    const lastSecond = Math.floor((sourceOutMs - 1) / 1000);
    for (let second = firstSecond; second <= lastSecond; second += 1) {
      const spanStartMs = Math.max(sourceInMs, second * 1000);
      const spanEndMs = Math.min(sourceOutMs, (second + 1) * 1000);
      const cue = cueAt(filmstrip, second * 1000 + 500);
      if (!cue) continue;
      tiles.push({
        leftPx: (spanStartMs - sourceInMs) * pxPerSourceMs,
        widthPx: (spanEndMs - spanStartMs) * pxPerSourceMs,
        url: cueImageUrl(filmstrip, cue),
      });
    }
    return tiles;
  }

  // Zoomed out: full-width tiles, each sampling the frame at its centre time.
  const count = Math.ceil(clipWidthPx / tileWidthPx);
  for (let i = 0; i < count; i += 1) {
    const leftPx = i * tileWidthPx;
    const widthPx = Math.min(tileWidthPx, clipWidthPx - leftPx);
    if (widthPx <= 0) break;
    const centreMs = Math.min(
      sourceInMs + (leftPx + tileWidthPx / 2) / pxPerSourceMs,
      sourceOutMs - 1
    );
    const cue = cueAt(filmstrip, centreMs);
    if (!cue) continue;
    tiles.push({ leftPx, widthPx, url: cueImageUrl(filmstrip, cue) });
  }
  return tiles;
}

/**
 * Measure a frame image's width/height ratio. Falls back to
 * {@link DEFAULT_FRAME_ASPECT} on error or timeout — a wrong-but-plausible
 * aspect only slightly letterboxes tiles; it must never block the strip.
 */
function measureFrameAspect(url: string, timeoutMs = 3000): Promise<number> {
  return new Promise((resolve) => {
    const img = new Image();
    const timer = setTimeout(() => resolve(DEFAULT_FRAME_ASPECT), timeoutMs);
    img.onload = () => {
      clearTimeout(timer);
      resolve(
        img.naturalWidth > 0 && img.naturalHeight > 0
          ? img.naturalWidth / img.naturalHeight
          : DEFAULT_FRAME_ASPECT
      );
    };
    img.onerror = () => {
      clearTimeout(timer);
      resolve(DEFAULT_FRAME_ASPECT);
    };
    img.src = url;
  });
}

interface ParsedFilmstrip {
  filmstrip: Filmstrip;
  aspect: number;
}

/** Resolve + parse an asset's filmstrip thumbnail track. */
export function useAssetFilmstrip(assetId: string | undefined): AssetFilmstrip {
  const scrub = useScrubThumbnailUrl(assetId);
  const vttUrl = scrub.data && scrub.data.length > 0 ? scrub.data : undefined;

  const parsed = useQuery({
    queryKey: ['video-editor', 'filmstrip', vttUrl ?? ''],
    enabled: Boolean(vttUrl),
    staleTime: FILMSTRIP_STALE_MS,
    // One retry for the media-session cookie race only (see whenMediaSessionReady).
    retry: 1,
    retryDelay: 1000,
    queryFn: async (): Promise<ParsedFilmstrip | null> => {
      await whenMediaSessionReady();
      const response = await fetch(vttUrl as string, { credentials: 'include' });
      // A 403 here is the cookie race — throw so the single retry can take
      // another run at it rather than caching a wrong "no filmstrip" answer.
      if (response.status === 403) {
        throw new Error('filmstrip forbidden — media cookie not ready');
      }
      if (!response.ok) return null;
      const filmstrip = parseFilmstripVtt(await response.text(), vttUrl as string);
      if (filmstrip.cues.length === 0) return null;
      // Measure the real frame aspect from the first frame (cached — the strip
      // will draw this same image), so tiles show whole frames uncropped.
      const aspect = await measureFrameAspect(cueImageUrl(filmstrip, filmstrip.cues[0]));
      return { filmstrip, aspect };
    },
  });

  const noFilmstrip =
    (scrub.isSuccess && !vttUrl) || // resolver settled: asset has no filmstrip
    (parsed.isSuccess && parsed.data == null) || // fetched but not usable
    parsed.isError; // fetch failed after its retry

  return {
    filmstrip: parsed.data?.filmstrip,
    aspect: parsed.data?.aspect ?? DEFAULT_FRAME_ASPECT,
    noFilmstrip,
  };
}
