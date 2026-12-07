import { describe, expect, it } from 'vitest';
import type { BinItem } from '../types';
import { binTierPlan } from './tierItems';

const item = (ref: BinItem['ref'], name: string): BinItem =>
  ({ ref, refKey: JSON.stringify(ref), addedAt: 0, display: { name, type: 'video' } }) as BinItem;

describe('binTierPlan', () => {
  it('takes whole assets once each, in bin order, and counts what it leaves out', () => {
    const plan = binTierPlan([
      item({ kind: 'asset', assetId: 'a-2' }, 'Second'),
      item(
        {
          kind: 'asset_segment',
          assetId: 'a-1',
          extent: {
            kind: 'time_range',
            timeRange: {
              start_time: { value: 0, rate: 25 },
              duration: { value: 25, rate: 25 },
            },
          },
        },
        'Clip'
      ),
      item({ kind: 'asset', assetId: 'a-1' }, 'First'),
      item({ kind: 'asset', assetId: 'a-2' }, 'Second again'),
      item({ kind: 'entity', entityId: 'e-1' } as BinItem['ref'], 'Jane Example'),
    ]);
    expect(plan.assetIds).toEqual(['a-2', 'a-1']);
    expect(plan.names).toEqual({ 'a-2': 'Second', 'a-1': 'First' });
    expect(plan.skippedCount).toBe(2);
  });

  it('is empty for an empty bin', () => {
    expect(binTierPlan([])).toEqual({ assetIds: [], names: {}, skippedCount: 0 });
  });
});
