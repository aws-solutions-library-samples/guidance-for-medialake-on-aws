/**
 * Span helpers — the client half of brush-to-zoom.
 *
 * Pinned: every range a brush or zoom button produces is one the API accepts
 * (≥ 10 min, ≤ 30 days, not in the future); the URL round-trips; and a label
 * still goes to the API as `?window=` while a range goes as `?from=&to=`.
 */

import { describe, expect, it } from 'vitest';
import {
  MAX_RANGE_SECONDS,
  MIN_RANGE_SECONDS,
  endsNow,
  isRange,
  makeRange,
  panSpan,
  searchForSpan,
  spanBounds,
  spanFromSearch,
  spanQuery,
  validateSpanSearch,
  zoomSpan,
} from '../utils/span';

const NOW = Date.UTC(2026, 9, 3, 12, 0, 0);
const HOUR = 3_600_000;
const secs = (ms: number) => Math.floor(ms / 1000);
const width = (span: string) => {
  const { start, end } = spanBounds(span as never, NOW);
  return (end - start) / 1000;
};

describe('makeRange', () => {
  it('encodes epoch seconds in order, whichever way the drag went', () => {
    expect(makeRange(NOW - HOUR, NOW - 2 * HOUR, NOW)).toBe(
      `range:${secs(NOW - 2 * HOUR)}-${secs(NOW - HOUR)}`
    );
  });

  it('widens a too-narrow selection around its centre', () => {
    const centre = NOW - 2 * HOUR;
    const span = makeRange(centre - 30_000, centre + 30_000, NOW);
    expect(width(span)).toBe(MIN_RANGE_SECONDS);
    const { start, end } = spanBounds(span, NOW);
    expect((start + end) / 2).toBeCloseTo(centre, -4);
  });

  it('shrinks a too-wide selection to its newest 30 days', () => {
    const span = makeRange(NOW - 40 * 24 * HOUR, NOW, NOW);
    expect(width(span)).toBe(MAX_RANGE_SECONDS);
    expect(spanBounds(span, NOW).end).toBe(NOW);
  });

  it('slides a range that runs past now back, keeping its width', () => {
    const span = makeRange(NOW - HOUR, NOW + HOUR, NOW);
    expect(spanBounds(span, NOW).end).toBe(NOW);
    expect(width(span)).toBe(2 * 3600);
  });
});

describe('zoom and pan', () => {
  it('zooming in from a label halves the span around its centre', () => {
    const span = zoomSpan('24h', 0.5, NOW);
    expect(isRange(span)).toBe(true);
    expect(width(span)).toBe(12 * 3600);
    expect(spanBounds(span, NOW).end).toBe(NOW - 6 * HOUR);
  });

  it('zooming out near now keeps the doubled width by sliding back', () => {
    const span = zoomSpan(makeRange(NOW - 2 * HOUR, NOW, NOW), 2, NOW);
    expect(width(span)).toBe(4 * 3600);
    expect(spanBounds(span, NOW).end).toBe(NOW);
  });

  it('pans by half a span and cannot pan into the future', () => {
    const base = makeRange(NOW - 4 * HOUR, NOW - 2 * HOUR, NOW);
    expect(spanBounds(panSpan(base, -0.5, NOW), NOW).start).toBe(NOW - 5 * HOUR);
    const later = panSpan(panSpan(base, 0.5, NOW), 0.5, NOW);
    expect(spanBounds(later, NOW).end).toBe(NOW);
    expect(endsNow(later, NOW)).toBe(true);
    expect(endsNow(base, NOW)).toBe(false);
  });
});

describe('API and URL mapping', () => {
  it('sends a label as window and a range as from/to', () => {
    expect(spanQuery('7d')).toEqual({ window: '7d' });
    expect(spanQuery('range:100-200' as never)).toEqual({ from: '100', to: '200' });
  });

  it('round-trips a zoom through the URL, keeping the base window', () => {
    const span = makeRange(NOW - 3 * HOUR, NOW - HOUR, NOW);
    const search = searchForSpan(span, '7d');
    expect(search).toEqual({ window: '7d', from: secs(NOW - 3 * HOUR), to: secs(NOW - HOUR) });
    expect(spanFromSearch(validateSpanSearch({ ...search }), NOW)).toBe(span);
  });

  it('omits the default window from the URL', () => {
    expect(searchForSpan('24h', '24h')).toEqual({ window: undefined });
  });

  it('ignores junk search params rather than failing the page', () => {
    expect(validateSpanSearch({ window: '3y', from: 'x', to: '5' })).toEqual({
      window: undefined,
      from: undefined,
      to: undefined,
    });
    expect(validateSpanSearch({ from: 200, to: 100 }).from).toBeUndefined();
    expect(spanFromSearch({}, NOW)).toBe('24h');
  });
});
