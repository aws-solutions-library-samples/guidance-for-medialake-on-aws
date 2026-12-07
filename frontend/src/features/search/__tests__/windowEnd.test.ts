import { describe, expect, it } from 'vitest';

import { relevanceWindowEnd } from '../windowEnd';
import type { SearchPlan } from '../types';

const plan = (over: Partial<SearchPlan>): SearchPlan => over as SearchPlan;

describe('relevanceWindowEnd', () => {
  it('names a window cut by retrieval depth and the per-asset cap', () => {
    expect(
      relevanceWindowEnd(
        plan({
          pagination: { regime: 'materialized', boundedAt: 300 },
          channels: [{ channelId: 'segment', total: 2562, documents: 100 }],
          diversity: { maxRowsPerAsset: 3, rowsSuppressed: 35 },
        })
      )
    ).toEqual({ perAsset: 3 });
  });

  it('names a depth cut alone without a per-asset clause', () => {
    expect(
      relevanceWindowEnd(
        plan({
          pagination: { regime: 'materialized' },
          channels: [{ channelId: 'segment', total: 500, documents: 100 }],
          diversity: { maxRowsPerAsset: 3, rowsSuppressed: 0 },
        })
      )
    ).toEqual({ perAsset: null });
  });

  it('is null when everything that matched is listed', () => {
    expect(
      relevanceWindowEnd(
        plan({
          pagination: { regime: 'materialized' },
          channels: [{ channelId: 'asset', total: 12, documents: 12 }],
          diversity: { rowsSuppressed: 0 },
        })
      )
    ).toBeNull();
  });

  it('is null for the unbounded composite pager and for no plan', () => {
    expect(
      relevanceWindowEnd(
        plan({
          pagination: { regime: 'composite' },
          channels: [{ channelId: 'segment', total: 2562, documents: 50 }],
        })
      )
    ).toBeNull();
    expect(relevanceWindowEnd(undefined)).toBeNull();
  });
});
