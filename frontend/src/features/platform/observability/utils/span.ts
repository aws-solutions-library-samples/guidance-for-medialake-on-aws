/**
 * Observability spans — a window label (`24h`) or an explicit zoomed range.
 *
 * A zoomed range is encoded as `range:<startEpochSeconds>-<endEpochSeconds>`, the same
 * key the API answers under, so one string is the React Query key, the `window` the
 * hooks are called with, and what the server echoes back. Labels go to the API as
 * `?window=`; ranges as `?from=&to=`, and the server picks a bucket period from the
 * range's span — which is what makes zooming in show *finer* detail rather than the
 * same buckets drawn wider.
 *
 * The limits here mirror the server's (`platform_ops/domain/time_range.py`) so a
 * brush can never produce a range the API refuses: at least 10 minutes, at most 30
 * days, ending no later than now and starting within CloudWatch's 15-month retention.
 */

import {
  DEFAULT_OBSERVABILITY_WINDOW,
  OBSERVABILITY_WINDOWS,
  type ObservabilityRange,
  type ObservabilitySpan,
  type ObservabilityWindow,
} from '../types';

export const MIN_RANGE_SECONDS = 600;
export const MAX_RANGE_SECONDS = 30 * 86400;
export const MAX_LOOKBACK_SECONDS = 455 * 86400;

const WINDOW_SECONDS: Record<ObservabilityWindow, number> = {
  '1h': 3600,
  '6h': 21600,
  '24h': 86400,
  '7d': 604800,
  '30d': 2592000,
};

const RANGE = /^range:(\d+)-(\d+)$/;

export function isWindowLabel(value: unknown): value is ObservabilityWindow {
  return (OBSERVABILITY_WINDOWS as readonly unknown[]).includes(value);
}

export function isRange(span: ObservabilitySpan): span is ObservabilityRange {
  return RANGE.test(span);
}

/** `{ start, end }` in epoch milliseconds. A label resolves against `now`. */
export function spanBounds(
  span: ObservabilitySpan,
  now: number = Date.now()
): { start: number; end: number } {
  const match = RANGE.exec(span);
  if (match) return { start: Number(match[1]) * 1000, end: Number(match[2]) * 1000 };
  const seconds = WINDOW_SECONDS[span as ObservabilityWindow] ?? WINDOW_SECONDS['24h'];
  return { start: now - seconds * 1000, end: now };
}

/**
 * The range key for `[start, end]`, adjusted to what the API accepts.
 *
 * A too-narrow selection widens around its centre (a stray 2-minute drag still lands
 * on something useful rather than a 400); a too-wide one shrinks to its newest 30
 * days; an end past now slides the range back so its width survives; a start beyond
 * retention is pulled forward.
 */
export function makeRange(
  startMs: number,
  endMs: number,
  now: number = Date.now()
): ObservabilityRange {
  let start = Math.min(startMs, endMs);
  let end = Math.max(startMs, endMs);
  if (end - start < MIN_RANGE_SECONDS * 1000) {
    const centre = (start + end) / 2;
    start = centre - (MIN_RANGE_SECONDS * 1000) / 2;
    end = centre + (MIN_RANGE_SECONDS * 1000) / 2;
  }
  if (end - start > MAX_RANGE_SECONDS * 1000) start = end - MAX_RANGE_SECONDS * 1000;
  if (end > now) {
    start -= end - now;
    end = now;
  }
  const earliest = now - MAX_LOOKBACK_SECONDS * 1000;
  if (start < earliest) {
    start = earliest;
    end = Math.max(end, start + MIN_RANGE_SECONDS * 1000);
  }
  return `range:${Math.floor(start / 1000)}-${Math.floor(end / 1000)}`;
}

/** Query parameters for the API. */
export function spanQuery(span: ObservabilitySpan): Record<string, string> {
  const match = RANGE.exec(span);
  if (match) return { from: match[1], to: match[2] };
  return { window: span };
}

/** Zoom in or out around the centre by `factor` (0.5 = in, 2 = out). */
export function zoomSpan(
  span: ObservabilitySpan,
  factor: number,
  now: number = Date.now()
): ObservabilityRange {
  const { start, end } = spanBounds(span, now);
  const centre = (start + end) / 2;
  const half = ((end - start) * factor) / 2;
  return makeRange(centre - half, centre + half, now);
}

/** Pan by `fraction` of the span (negative = earlier). */
export function panSpan(
  span: ObservabilitySpan,
  fraction: number,
  now: number = Date.now()
): ObservabilityRange {
  const { start, end } = spanBounds(span, now);
  const shift = (end - start) * fraction;
  return makeRange(start + shift, end + shift, now);
}

/** True when the span already ends at (about) now, so "later" has nowhere to go. */
export function endsNow(span: ObservabilitySpan, now: number = Date.now()): boolean {
  return now - spanBounds(span, now).end < 60_000;
}

/**
 * The page's search params for a span. `window` is the base label kept while zoomed,
 * so "Reset zoom" returns to it and the window buttons still show where you came from.
 */
export interface SpanSearch {
  window?: ObservabilityWindow;
  from?: number;
  to?: number;
}

export function validateSpanSearch(search: Record<string, unknown>): SpanSearch {
  const from = Number(search.from);
  const to = Number(search.to);
  const hasRange = Number.isFinite(from) && Number.isFinite(to) && from > 0 && to > from;
  return {
    window: isWindowLabel(search.window) ? search.window : undefined,
    from: hasRange ? Math.floor(from) : undefined,
    to: hasRange ? Math.floor(to) : undefined,
  };
}

/** The span a page's search params describe. A range in the URL is re-normalised. */
export function spanFromSearch(search: SpanSearch, now: number = Date.now()): ObservabilitySpan {
  if (search.from !== undefined && search.to !== undefined) {
    return makeRange(search.from * 1000, search.to * 1000, now);
  }
  return search.window ?? DEFAULT_OBSERVABILITY_WINDOW;
}

/** Search params that select `span`, keeping `base` as the label to reset to. */
export function searchForSpan(span: ObservabilitySpan, base: ObservabilityWindow): SpanSearch {
  const match = RANGE.exec(span);
  if (!match) {
    return {
      window: span === DEFAULT_OBSERVABILITY_WINDOW ? undefined : (span as ObservabilityWindow),
    };
  }
  return {
    window: base === DEFAULT_OBSERVABILITY_WINDOW ? undefined : base,
    from: Number(match[1]),
    to: Number(match[2]),
  };
}
