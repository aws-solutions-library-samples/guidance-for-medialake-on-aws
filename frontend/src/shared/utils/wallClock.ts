/**
 * Wall-clock time for a live-source asset.
 *
 * A live-source asset's own time counts from its timeline's `start`, so a source weeks
 * old reads `1588:10:41`. When the timeline declares a real clock
 * (`mediaTimeline.clock.kind` `epoch_utc` or `epoch_tai`), its media time IS wall time,
 * and every asset time can be shown as the time of day it was recorded:
 *
 * - `epoch_utc` media time is Unix time;
 * - `epoch_tai` runs {@link TAI_UTC_OFFSET_SECONDS} ahead of UTC (the backend's
 *   live-source metrics and the MCP viewer read it the same way);
 * - a declared `offsetSeconds` is added; `unknown`, or no clock, has no wall time.
 *
 * Times are shown in the user's chosen zone (`timeZone.ts`), the device's by default,
 * as `HH:MM:SS`, and the recorded instant as ISO 8601 with that zone's offset
 * (`2026-12-14T15:56:48-05:00`). Pure apart from reading the preferred zone.
 */

import { deviceTimeZone, preferredTimeZone } from './timeZone';

/** TAI − UTC since 2017-01-01 (no leap second has been announced since). */
export const TAI_UTC_OFFSET_SECONDS = 37;

/** The clocks whose media time is wall time. */
const WALL_CLOCKS = new Set(['epoch_utc', 'epoch_tai']);

export interface MediaClock {
  kind: string;
  offsetSeconds?: number | null;
}

/** What a wall clock needs from a media timeline (ns strings, as the API sends them). */
export interface ClockedTimeline {
  start?: string | null;
  clock?: MediaClock | null;
}

function nsToMs(value: string | null | undefined): number | null {
  if (typeof value !== 'string' || !/^\d+$/.test(value)) return null;
  // BigInt: epoch nanoseconds exceed what a double holds exactly.
  return Number(BigInt(value) / 1_000_000n);
}

/**
 * The UTC instant (epoch ms) of the asset's own time 0 — its timeline's `start` — or
 * `null` when the timeline has no wall clock.
 */
export function wallOriginMs(timeline: ClockedTimeline | null | undefined): number | null {
  const kind = timeline?.clock?.kind;
  if (!kind || !WALL_CLOCKS.has(kind)) return null;
  const start = nsToMs(timeline?.start);
  if (start === null) return null;
  let seconds = kind === 'epoch_tai' ? -TAI_UTC_OFFSET_SECONDS : 0;
  const offset = timeline?.clock?.offsetSeconds;
  if (typeof offset === 'number' && Number.isFinite(offset)) seconds += offset;
  return start + Math.round(seconds * 1000);
}

/** The zone times are shown in: the user's choice, else the device's. */
function zone(explicit?: string): string | undefined {
  return explicit || preferredTimeZone() || deviceTimeZone() || undefined;
}

interface Parts {
  year: string;
  month: string;
  day: string;
  hour: string;
  minute: string;
  second: string;
  offset: string;
}

function parts(epochMs: number, timeZone?: string): Parts {
  const formatter = new Intl.DateTimeFormat('en-US', {
    timeZone: zone(timeZone),
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hourCycle: 'h23',
    timeZoneName: 'longOffset',
  });
  const out: Record<string, string> = {};
  for (const part of formatter.formatToParts(new Date(epochMs))) out[part.type] = part.value;
  // `longOffset` reads `GMT-05:00`, or a bare `GMT` at UTC.
  const name = out.timeZoneName ?? 'GMT';
  const offset = name === 'GMT' || name === 'UTC' ? '+00:00' : name.replace(/^(GMT|UTC)/, '');
  return {
    year: out.year,
    month: out.month,
    day: out.day,
    hour: out.hour === '24' ? '00' : out.hour,
    minute: out.minute,
    second: out.second,
    offset,
  };
}

/** `HH:MM:SS` of an instant in the user's zone. */
export function formatWallTime(epochMs: number, timeZone?: string): string {
  const p = parts(epochMs, timeZone);
  return `${p.hour}:${p.minute}:${p.second}`;
}

/** ISO 8601 with the zone's offset: `2026-12-14T15:56:48-05:00`. */
export function formatIsoWithOffset(epochMs: number, timeZone?: string): string {
  const p = parts(epochMs, timeZone);
  return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}:${p.second}${p.offset}`;
}

/**
 * A formatter for asset times (ms from the asset's time 0): wall-clock `HH:MM:SS` when
 * the asset has a wall clock, else `fallback` (each surface's own `mm:ss`).
 */
export function assetTimeFormatter(
  origin: number | null,
  fallback: (ms: number) => string
): (ms: number) => string {
  if (origin === null) return fallback;
  return (ms: number) => formatWallTime(origin + ms);
}
