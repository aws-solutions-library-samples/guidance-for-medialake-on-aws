/**
 * bulkDeleteWithResubmit — ids the server ran out of time for are resubmitted, and the
 * merged answer keeps the caller's order and honest totals.
 */
import { describe, expect, it, vi } from 'vitest';
import { bulkDeleteWithResubmit, type BulkDeleteAssetsResponse } from '../index';

function answer(results: BulkDeleteAssetsResponse['results']): BulkDeleteAssetsResponse {
  return { deleted: 0, failed: 0, notAttempted: 0, results };
}

describe('bulkDeleteWithResubmit', () => {
  it('sends one request when the server gets to everything', async () => {
    const post = vi.fn(async (ids: string[]) =>
      answer(ids.map((assetId) => ({ assetId, result: 'deleted' as const })))
    );
    const out = await bulkDeleteWithResubmit(['a', 'b'], post);
    expect(post).toHaveBeenCalledTimes(1);
    expect(out).toMatchObject({ deleted: 2, failed: 0, notAttempted: 0 });
  });

  it('resubmits only the notAttempted ids and merges in the original order', async () => {
    const post = vi
      .fn()
      .mockResolvedValueOnce(
        answer([
          { assetId: 'a', result: 'deleted' },
          { assetId: 'b', result: 'notAttempted', code: 'NOT_ATTEMPTED' },
          { assetId: 'c', result: 'rejected', code: 'ASSET_NOT_DELETABLE', status: 'quarantined' },
          { assetId: 'd', result: 'notAttempted', code: 'NOT_ATTEMPTED' },
        ])
      )
      .mockResolvedValueOnce(
        answer([
          { assetId: 'b', result: 'deleted' },
          { assetId: 'd', result: 'deleted' },
        ])
      );
    const out = await bulkDeleteWithResubmit(['a', 'b', 'c', 'd'], post);
    expect(post).toHaveBeenNthCalledWith(2, ['b', 'd']);
    expect(out.results.map((r) => [r.assetId, r.result])).toEqual([
      ['a', 'deleted'],
      ['b', 'deleted'],
      ['c', 'rejected'],
      ['d', 'deleted'],
    ]);
    expect(out).toMatchObject({ deleted: 3, failed: 1, notAttempted: 0 });
  });

  it('stops when a round makes no progress instead of repeating it', async () => {
    const post = vi.fn(async (ids: string[]) =>
      answer(ids.map((assetId) => ({ assetId, result: 'notAttempted' as const })))
    );
    const out = await bulkDeleteWithResubmit(['a', 'b'], post);
    expect(post).toHaveBeenCalledTimes(1);
    expect(out).toMatchObject({ deleted: 0, failed: 0, notAttempted: 2 });
  });

  it('is bounded even when every round makes a little progress', async () => {
    let remaining = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h'];
    const post = vi.fn(async (ids: string[]) => {
      const [first, ...rest] = ids;
      remaining = rest;
      return answer([
        { assetId: first, result: 'deleted' as const },
        ...rest.map((assetId) => ({ assetId, result: 'notAttempted' as const })),
      ]);
    });
    const out = await bulkDeleteWithResubmit([...remaining], post);
    expect(post).toHaveBeenCalledTimes(4);
    expect(out.deleted).toBe(4);
    expect(out.notAttempted).toBe(4);
  });

  it('reports an id the server never mentioned instead of dropping it', async () => {
    const post = vi.fn(async () => answer([{ assetId: 'a', result: 'deleted' as const }]));
    const out = await bulkDeleteWithResubmit(['a', 'b'], post);
    expect(out.results.find((r) => r.assetId === 'b')).toMatchObject({ result: 'notAttempted' });
  });
});
