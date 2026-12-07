/**
 * Live-source assets: assets a connector that watches sources registered, whose media
 * lives in the source's store and grows while the source is open.
 *
 * Recognised by what the read carries (`mediaTimeline`, `sourceRef`), never by
 * connector type.
 */

import { cueImageUrl, parseFilmstripVtt } from '@/shared/utils/filmstrip';
import type { AssetBase, MediaLiveness, MediaTimeline } from '../types';

/** Whether the asset is a live source (plays an HLS stream, not a file). */
export function isLiveSourceAsset(
  asset: Pick<AssetBase, 'mediaTimeline' | 'sourceRef'> | null | undefined
): boolean {
  return Boolean(asset?.mediaTimeline || asset?.sourceRef);
}

/**
 * Which manifest the asset plays: the live one while the source is open (`live` or
 * `stalled` — a stalled source may still grow), the range one once it is complete.
 */
export function sourcePlaybackPhase(
  liveness: MediaLiveness | null | undefined
): 'live' | 'complete' {
  return liveness === 'complete' ? 'complete' : 'live';
}

/**
 * Fallback re-read intervals for a live-source asset, used while no realtime frame
 * can tell the page that something changed (today always; once the asset page
 * subscribes to `asset.timeline` / `segment.range`, only while the socket is down).
 *
 * 60 s while the source is live: a window lands about once a minute, so reading
 * faster finds nothing new. 5 minutes while it is stalled: nothing is landing, and the
 * server announces the recovery. Never while complete.
 */
export const LIVE_SOURCE_FALLBACK_POLL_MS = 60_000;
export const STALLED_SOURCE_FALLBACK_POLL_MS = 300_000;

/** The `refetchInterval` for a live-source read, from the liveness it last read. */
export function liveSourceRefetchInterval(
  liveness: MediaLiveness | null | undefined
): number | false {
  if (liveness === 'complete') return false;
  if (liveness === 'stalled') return STALLED_SOURCE_FALLBACK_POLL_MS;
  return LIVE_SOURCE_FALLBACK_POLL_MS;
}

/** A lane read's range, in ms relative to the media-timeline start. */
export interface LaneRange {
  fromMs: number;
  toMs: number;
}

/** How far back from the head a live lane is read, and how far past it. */
export const LIVE_TAIL_BACK_MS = 15 * 60_000;
export const LIVE_TAIL_AHEAD_MS = 2 * 60_000;

/**
 * The range a lane surface reads on an OPEN source: the tail of the timeline, from
 * 15 minutes before the head to two minutes past it, quantised to the minute so the
 * query key holds still between windows. A live or stalled source's lanes are read by
 * range only (`400 RANGE_REQUIRED` otherwise); a completed source and a file read whole.
 *
 * This is the compatibility slice of the viewport read (live-source-read-efficiency
 * task 5.3): the window in view plus a buffer, slid with the playhead, replaces it.
 */
export function liveTailRange(timeline: MediaTimeline | null | undefined): LaneRange | null {
  if (!timeline || timeline.liveness === 'complete') return null;
  let headRelMs: number;
  try {
    headRelMs = Number((BigInt(timeline.head) - BigInt(timeline.start)) / 1_000_000n);
  } catch {
    return null;
  }
  if (!Number.isFinite(headRelMs) || headRelMs < 0) headRelMs = 0;
  const headMinute = Math.floor(headRelMs / 60_000) * 60_000;
  return {
    fromMs: Math.max(0, headMinute - LIVE_TAIL_BACK_MS),
    toMs: headMinute + LIVE_TAIL_AHEAD_MS,
  };
}

const NS_PATTERN = /^(0|[1-9][0-9]*)$/;

/** A nanosecond decimal string as a BigInt, or `null` when it is not one. */
function nsOf(value: string | null | undefined): bigint | null {
  return value && NS_PATTERN.test(value) ? BigInt(value) : null;
}

/** Epoch milliseconds for a nanosecond decimal string, or `null` when it is not one. */
export function nsToEpochMs(value: string | null | undefined): number | null {
  const ns = nsOf(value);
  return ns === null ? null : Number(ns / 1_000_000n);
}

/**
 * How far after `start` the store still holds media, in ms: 0 when the timeline does
 * not say, or says no later than `start`. Coordinates stay relative to `start`, so cut
 * ranges, windows and markers do not shift when the store deletes old media.
 */
export function availableFromRelMs(
  timeline: Pick<MediaTimeline, 'start' | 'availableFrom'> | null | undefined
): number {
  const start = nsOf(timeline?.start);
  const from = nsOf(timeline?.availableFrom);
  if (start === null || from === null || from <= start) return 0;
  return Number((from - start) / 1_000_000n);
}

/**
 * How much later than the timeline's start `availableFrom` must be before media counts as
 * missing (ms). Above segment-alignment jitter (a first segment starting a fraction of a
 * second before or after the hour), below one deleted segment (about 7 s).
 */
export const AVAILABLE_FROM_TOLERANCE_MS = 1000;

/**
 * Whether the store has actually deleted media at the start of this timeline: its
 * `availableFrom` is later than `start` by more than {@link AVAILABLE_FROM_TOLERANCE_MS}.
 * Drives the "Available from" footer, which otherwise showed on every hour whose first
 * segment did not start exactly on the hour.
 */
export function isMediaMissingBeforeStart(
  timeline: Pick<MediaTimeline, 'start' | 'availableFrom'> | null | undefined
): boolean {
  return availableFromRelMs(timeline) > AVAILABLE_FROM_TOLERANCE_MS;
}

/**
 * Whether the store has deleted all of this media: the source (or cut) is complete and
 * its media begins no earlier than its end. The asset and its analysis stay.
 */
export function isGoneFromStore(
  timeline: Partial<Pick<MediaTimeline, 'end' | 'availableFrom'>> | null | undefined
): boolean {
  const end = nsOf(timeline?.end);
  const from = nsOf(timeline?.availableFrom);
  return end !== null && from !== null && from >= end;
}

/** The store's first instant as flow time in seconds (ms precision), or `null`. */
export function availableFromSeconds(
  timeline: Pick<MediaTimeline, 'availableFrom'> | null | undefined
): number | null {
  const from = nsOf(timeline?.availableFrom);
  return from === null ? null : Number(from / 1_000_000n) / 1000;
}

/**
 * The earliest player time (seconds) the store still holds media for: flow time minus
 * the flow time media time 0 maps to. 0 when either is unknown or the load began later.
 */
export function minPlayerSeconds(
  availableFromFlowSeconds: number | null,
  mediaStartFlowSeconds: number | null
): number {
  if (availableFromFlowSeconds === null || mediaStartFlowSeconds === null) return 0;
  return Math.max(0, availableFromFlowSeconds - mediaStartFlowSeconds);
}

/**
 * The scrub track's shift: how far into the hour's own timeline (seconds) the player's
 * media time 0 sits. A live hour's filmstrip cues are seconds from the timeline's
 * `start`; a TAMS load starts wherever its range began (`mediaStartFlowSeconds`, the
 * flow time Omakase mapped to 0), so player time is `cue − offset`. `null` until the
 * load has started, or when the timeline's start is not a nanosecond string.
 */
export function thumbnailOffsetSeconds(
  mediaStartFlowSeconds: number | null,
  timelineStartNs: string | null | undefined
): number | null {
  const start = nsOf(timelineStartNs);
  if (mediaStartFlowSeconds === null || start === null) return null;
  return mediaStartFlowSeconds - Number(start / 1_000_000n) / 1000;
}

/** Below this shift (seconds) the track is used as stored, without a rewrite. */
export const THUMBNAIL_OFFSET_TOLERANCE_SECONDS = 0.05;

function vttTimestamp(ms: number): string {
  const total = Math.max(0, Math.round(ms));
  const hours = Math.floor(total / 3_600_000);
  const minutes = Math.floor((total % 3_600_000) / 60_000);
  const seconds = Math.floor((total % 60_000) / 1000);
  const millis = total % 1000;
  const pad = (n: number, width = 2) => String(n).padStart(width, '0');
  return `${pad(hours)}:${pad(minutes)}:${pad(seconds)}.${pad(millis, 3)}`;
}

/**
 * A filmstrip VTT moved into the player's time: every cue shifted by `−offsetSeconds`,
 * cues that end at or before 0 dropped (a cue that straddles 0 starts at 0), and every
 * target made absolute against the VTT's own URL. The rewritten track is served from a
 * `blob:` URL, against which the stored relative targets (`scrub/00012000.jpg`) would
 * not resolve.
 */
export function shiftThumbnailVtt(text: string, vttUrl: string, offsetSeconds: number): string {
  const filmstrip = parseFilmstripVtt(text, vttUrl);
  const offsetMs = offsetSeconds * 1000;
  const lines = ['WEBVTT', ''];
  for (const cue of filmstrip.cues) {
    const endMs = cue.endMs - offsetMs;
    if (endMs <= 0) continue;
    const startMs = Math.max(0, cue.startMs - offsetMs);
    lines.push(`${vttTimestamp(startMs)} --> ${vttTimestamp(endMs)}`);
    lines.push(cueImageUrl(filmstrip, cue), '');
  }
  return lines.join('\n');
}
