import { describe, expect, it } from 'vitest';
import { durationParts, seriesTotal, sourceStats } from '../sourceStats';

describe('sourceStats', () => {
  it('takes the largest lag and failure streak the sources say', () => {
    expect(
      sourceStats([
        { sourceRef: 'a', headLagSeconds: 4.7, failureCount: 0 },
        { sourceRef: 'b', headLagSeconds: 40, failureCount: 3 },
        { sourceRef: 'c' },
      ])
    ).toEqual({ maxHeadLagSeconds: 40, maxFailureCount: 3 });
  });

  it('says nothing when no source says it', () => {
    expect(sourceStats([{ sourceRef: 'a', headLagSeconds: null }])).toEqual({
      maxHeadLagSeconds: null,
      maxFailureCount: null,
    });
  });
});

describe('seriesTotal', () => {
  const series = [
    { metric: 'derivedAssets', label: '', unit: 'Count', datapoints: [{ t: 'a', v: 2 }] },
    { metric: 'windowsAnnounced', label: '', unit: 'Count', datapoints: [] },
  ];

  it('sums a served series and tells an absent one from a measured zero', () => {
    expect(seriesTotal(series, 'derivedAssets')).toBe(2);
    expect(seriesTotal(series, 'windowsAnnounced')).toBe(0);
    expect(seriesTotal(series, 'storeErrors')).toBeNull();
    expect(seriesTotal(undefined, 'derivedAssets')).toBeNull();
  });
});

describe('durationParts', () => {
  it('names a duration in the unit that reads best', () => {
    expect(durationParts(4.72)).toEqual({ value: '4.7', unit: 'SECONDS' });
    expect(durationParts(41.7)).toEqual({ value: '42', unit: 'SECONDS' });
    expect(durationParts(150)).toEqual({ value: '3', unit: 'MINUTES' });
    expect(durationParts(5400)).toEqual({ value: '1.5', unit: 'HOURS' });
    expect(durationParts(172800)).toEqual({ value: '2.0', unit: 'DAYS' });
  });
});
