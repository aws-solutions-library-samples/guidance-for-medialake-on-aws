import { describe, expect, it } from 'vitest';
import type { BinItem } from '../types';
import { binDownloadPlan } from './downloadItems';

const range = {
  kind: 'time_range' as const,
  timeRange: { start_time: { value: 1, rate: 1 }, duration: { value: 2, rate: 1 } },
};

function item(ref: BinItem['ref'], type: BinItem['display']['type'], refKey: string): BinItem {
  return { ref, refKey, addedAt: 0, display: { name: refKey, type } };
}

describe('binDownloadPlan', () => {
  it('keeps whole assets once and turns video/audio time ranges into clips', () => {
    const plan = binDownloadPlan([
      item({ kind: 'asset', assetId: 'a' }, 'video', 'A1'),
      item({ kind: 'asset', assetId: 'a' }, 'video', 'A1-again'),
      item({ kind: 'asset_segment', assetId: 'a', extent: range }, 'video', 'S1'),
      item({ kind: 'asset_segment', assetId: 'b', extent: range }, 'audio', 'S2'),
      item({ kind: 'asset_segment', assetId: 'b', extent: range }, 'audio', 'S2'),
    ]);
    expect(plan.items).toEqual([
      { assetId: 'a' },
      { assetId: 'a', extent: range },
      { assetId: 'b', extent: range },
    ]);
    expect(plan.segmentCount).toBe(2);
    expect(plan.skippedCount).toBe(0);
  });

  it('counts what it cannot download', () => {
    const plan = binDownloadPlan([
      item({ kind: 'entity', entityId: 'e' }, 'other', 'E'),
      item({ kind: 'asset_segment', assetId: 'i', extent: range }, 'image', 'I'),
      item(
        {
          kind: 'asset_segment',
          assetId: 'v',
          extent: { kind: 'page_range', pageStart: 1, pageEnd: 2 },
        },
        'video',
        'P'
      ),
    ]);
    expect(plan.items).toEqual([]);
    expect(plan.skippedCount).toBe(3);
  });
});

describe('binDownloadPlan segment kinds', () => {
  const box = { x: 0, y: 0, width: 0.5, height: 0.5 };
  it('downloads stills, crops and pages where there is a file to cut', () => {
    const plan = binDownloadPlan([
      item(
        {
          kind: 'asset_segment',
          assetId: 'v',
          extent: { kind: 'time_point', time: { value: 1, rate: 1 } },
        },
        'video',
        'P'
      ),
      item({ kind: 'asset_segment', assetId: 'i', extent: { kind: 'region', box } }, 'image', 'R1'),
      item(
        {
          kind: 'asset_segment',
          assetId: 'v',
          extent: { kind: 'region', box, frameTime: { value: 2, rate: 1 } },
        },
        'video',
        'R2'
      ),
      item(
        {
          kind: 'asset_segment',
          assetId: 'd',
          extent: { kind: 'page_range', pageStart: 2, pageEnd: 3 },
        },
        'document',
        'G'
      ),
    ]);
    expect(plan.items).toHaveLength(4);
    expect(plan.segmentCount).toBe(4);
    expect(plan.skippedCount).toBe(0);
  });

  it('leaves out a point in audio and a video region with no frame', () => {
    const plan = binDownloadPlan([
      item(
        {
          kind: 'asset_segment',
          assetId: 'a',
          extent: { kind: 'time_point', time: { value: 1, rate: 1 } },
        },
        'audio',
        'A'
      ),
      item({ kind: 'asset_segment', assetId: 'v', extent: { kind: 'region', box } }, 'video', 'V'),
    ]);
    expect(plan.items).toEqual([]);
    expect(plan.skippedCount).toBe(2);
  });
});
