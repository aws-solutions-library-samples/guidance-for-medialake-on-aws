/**
 * "Details" on a moment opens the MOMENT, not frame 0 of the asset.
 *
 * Reported from the deployed environment: pressing the card opened at the timecode while
 * the Details button — the labelled, discoverable route out of the same card — went to the
 * start of a 55-minute screener. Both routes now resolve through `resultRowTarget`.
 */
import { describe, expect, it } from 'vitest';

import { resultRowTarget } from '../components/ContentResultList';

// `documentKind: 'asset'` is load-bearing: `hasSemanticMoment` gates on it, and without
// it the row is treated as having no interval at all.
const moment = {
  documentKind: 'asset',
  assetId: 'a-1',
  startMs: 1_575_000,
  endMs: 1_588_500,
  semanticMoment: { granularity: 'segment' },
} as never;

describe('resultRowTarget', () => {
  it('carries the in point as seconds so the player opens there', () => {
    const target = resultRowTarget(moment);

    expect(target.to).toBe('/assets/$assetId');
    expect(target.params).toEqual({ assetId: 'a-1' });
    expect(target.search.t).toBeCloseTo(1575, 0);
  });

  it('carries the out point only when it is after the seek point', () => {
    const target = resultRowTarget(moment);

    // A span ending before the seek point would render as a highlight the playhead has
    // already passed.
    expect(target.search.te).toBeGreaterThan(target.search.t as number);
  });

  it('omits the offset entirely for a row with no interval', () => {
    const target = resultRowTarget({ assetId: 'a-2' } as never);

    // `t=NaN` fails the asset route's param validation and takes the navigation down.
    expect(target.search.t).toBeUndefined();
    expect(target.search.source).toBe('search');
  });
});
