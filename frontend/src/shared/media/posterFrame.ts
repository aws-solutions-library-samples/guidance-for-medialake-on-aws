/**
 * The frame an asset shows before it plays: the image N seconds in, looked up at display time.
 *
 * WHY A LOOKUP AND NOT A FILE. The pipeline captures one frame per second and indexes them in a
 * WebVTT filmstrip, so the frame at second N already exists for every processed video. Asking the
 * filmstrip for it — rather than reading a stored `poster.jpg` — means the second is a
 * deployment setting that can be changed later and applies to every asset already ingested,
 * with nothing reprocessed. `poster.jpg` (written by the pipeline at ingest) stays as the
 * fallback for when the lookup finds nothing.
 *
 * WHY ONLY THE HEAD OF THE FILMSTRIP. A filmstrip has one cue per second (~100 bytes each), so a
 * two-hour video is ~0.7 MB of text — fine for one search card, ruinous for a grid of fifty.
 * The poster second is nearly always near the start, so the first few KB are enough, read with
 * an HTTP Range request. If the target second is beyond what the head covers, the whole track is
 * read instead, so a large setting still works — it just costs what it costs.
 */
import { whenMediaSessionReady } from '@/shared/api/mediaSession';
import { cueAt, cueImageUrl, parseFilmstripVtt, type Filmstrip } from '@/shared/utils/filmstrip';
import { resolveFilmstripUrl } from './filmstripSource';

/** Bytes requested from the start of the filmstrip: ~40 cues, comfortably past the default 3 s. */
export const FILMSTRIP_HEAD_BYTES = 4096;

/** A poster frame: the image to draw and where in the media it is from. */
export interface PosterFrame {
  /** Absolute URL of the frame image. */
  imageUrl: string;
  /** Start of the cue the frame came from, in milliseconds. */
  frameAtMs: number;
}

export const posterFrameKeys = {
  all: ['asset-poster'] as const,
  frame: (assetId: string, seconds: number) =>
    [...posterFrameKeys.all, 'frame', assetId, seconds] as const,
};

/**
 * Parse the beginning of a filmstrip.
 *
 * A byte-limited read can end mid-cue — even mid-filename, which would name a different image —
 * so unless the text reaches the end of the file, everything after the last blank line (the cue
 * separator) is discarded. A cue is trusted only once the blank line after it has been seen.
 */
export function parseFilmstripHead(text: string, baseUrl: string, complete: boolean): Filmstrip {
  if (complete) return parseFilmstripVtt(text, baseUrl);
  const cut = text.search(/(?:\r?\n){2}(?![\s\S]*(?:\r?\n){2})/);
  const trusted = cut === -1 ? '' : text.slice(0, cut);
  return parseFilmstripVtt(trusted, baseUrl);
}

/**
 * Whether a head read answers "which frame is at `positionMs`".
 *
 * The nearest cue to a position is the last cue at or before it or the first at or after it, so
 * the head decides the question exactly when it holds a cue starting at or after the position
 * (or holds the whole file). Anything less could miss a nearer cue further on.
 */
export function headCoversPosition(
  filmstrip: Filmstrip,
  complete: boolean,
  positionMs: number
): boolean {
  if (complete) return true;
  const last = filmstrip.cues[filmstrip.cues.length - 1];
  return last !== undefined && last.startMs >= positionMs;
}

/** Whether a `Content-Range: bytes a-b/total` header says the response reached the end. */
export function rangeReachesEnd(contentRange: string | null): boolean {
  if (!contentRange) return false;
  const match = /bytes\s+\d+-(\d+)\/(\d+|\*)/i.exec(contentRange);
  if (!match || match[2] === '*') return false;
  return Number(match[1]) + 1 >= Number(match[2]);
}

/** The frame for a position within an already-parsed filmstrip, or `undefined` for an empty one. */
export function frameFromFilmstrip(
  filmstrip: Filmstrip,
  positionMs: number
): PosterFrame | undefined {
  const cue = cueAt(filmstrip, positionMs);
  return cue ? { imageUrl: cueImageUrl(filmstrip, cue), frameAtMs: cue.startMs } : undefined;
}

type FetchInit = NonNullable<Parameters<typeof fetch>[1]>;

async function readFilmstrip(url: string, init: FetchInit): Promise<Response> {
  const response = await fetch(url, { credentials: 'include', ...init });
  // Thrown, not swallowed: a 403 here is the media-cookie race, and throwing lets the one retry
  // take another run at it. Returning `null` would be cached as "this asset has no frames",
  // which is a different and wrong answer.
  if (response.status === 403) {
    throw new Error(`filmstrip forbidden (${response.status}) — media cookie not ready`);
  }
  return response;
}

/**
 * Look up the frame at `seconds` for an asset, or `null` when it has none.
 *
 * `null` covers every "no frame here" answer — no filmstrip, an unreadable one, an empty one —
 * because the caller's response is the same for all of them: fall back to the asset's poster.
 */
export async function fetchPosterFrame(
  assetId: string,
  seconds: number,
  signal?: AbortSignal
): Promise<PosterFrame | null> {
  const url = await resolveFilmstripUrl(assetId);
  if (!url) return null;
  // Bounded — resolves anyway if no mint is coming, so this can never hang.
  await whenMediaSessionReady();
  const positionMs = seconds * 1000;

  const head = await readFilmstrip(url, {
    signal,
    headers: { Range: `bytes=0-${FILMSTRIP_HEAD_BYTES - 1}` },
  });
  if (!head.ok) return null;
  // 200 means the server ignored the Range and sent everything; 206 is a slice.
  const complete = head.status !== 206 || rangeReachesEnd(head.headers.get('content-range'));
  const slice = parseFilmstripHead(await head.text(), url, complete);

  let filmstrip = slice;
  if (!headCoversPosition(slice, complete, positionMs)) {
    const full = await readFilmstrip(url, { signal });
    if (!full.ok) return null;
    filmstrip = parseFilmstripVtt(await full.text(), url);
  }
  return frameFromFilmstrip(filmstrip, positionMs) ?? null;
}

/** How long a found frame stays fresh: a filmstrip is immutable for a representation version. */
const FOUND_STALE_MS = 30 * 60 * 1000;
/** A "no frame" answer expires quickly — the asset may simply still be processing. */
const MISSING_STALE_MS = 60 * 1000;

/**
 * The query for one asset's poster frame. ONE definition, so every reader shares its cache.
 *
 * One retry, for the cookie race only: a missing filmstrip resolves to `null` without throwing,
 * so it never reaches the retry.
 */
export function posterFrameQuery(assetId: string, seconds: number) {
  return {
    queryKey: posterFrameKeys.frame(assetId, seconds),
    retry: 1,
    retryDelay: 1000,
    staleTime: (query: { state: { data: PosterFrame | null | undefined } }) =>
      query.state.data ? FOUND_STALE_MS : MISSING_STALE_MS,
    queryFn: ({ signal }: { signal?: AbortSignal }) => fetchPosterFrame(assetId, seconds, signal),
  };
}
