import { describe, expect, it, vi } from 'vitest';
import { hasActiveFilters, probeUnfiltered } from '../activityLoadAround';
import type { ActivityPage } from '../lifecycle';

const page = (ids: string[], nextCursor: string | null): ActivityPage => ({
  items: ids.map((activityId) => ({ activityId }) as never),
  nextCursor,
});

describe('probeUnfiltered', () => {
  it('finds a row on a later page', async () => {
    const fetchPage = vi
      .fn()
      .mockResolvedValueOnce(page(['a'], 'c2'))
      .mockResolvedValueOnce(page(['target'], null));
    expect(await probeUnfiltered('e1', 'target', 20, fetchPage)).toBe('filtered');
    expect(fetchPage).toHaveBeenNthCalledWith(1, null);
    expect(fetchPage).toHaveBeenNthCalledWith(2, 'c2');
  });

  it('is unavailable when the feed ends without it', async () => {
    const fetchPage = vi.fn().mockResolvedValue(page(['a'], null));
    expect(await probeUnfiltered('e1', 'target', 20, fetchPage)).toBe('unavailable');
    expect(fetchPage).toHaveBeenCalledTimes(1);
  });

  it('gives up at the bound and says it may be further back', async () => {
    const fetchPage = vi.fn().mockResolvedValue(page(['a'], 'more'));
    expect(await probeUnfiltered('e1', 'target', 3, fetchPage)).toBe('too-far');
    expect(fetchPage).toHaveBeenCalledTimes(3);
  });

  it('propagates a read failure to the caller', async () => {
    await expect(
      probeUnfiltered('e1', 't', 3, vi.fn().mockRejectedValue(new Error('down')))
    ).rejects.toThrow('down');
  });
});

describe('hasActiveFilters', () => {
  it('is false for none or an empty kind list, true for any narrowing', () => {
    expect(hasActiveFilters({})).toBe(false);
    expect(hasActiveFilters({ kind: [] })).toBe(false);
    for (const f of [
      { kind: ['x'] },
      { actorType: 'user' },
      { runId: 'r' },
      { batchId: 'b' },
      { from: 'x' },
      { to: 'x' },
    ]) {
      expect(hasActiveFilters(f)).toBe(true);
    }
  });
});
