/**
 * Tests for the agents tiered invocation read.
 *
 * The properties worth pinning are the ones that keep the UI honest: the tier reaches the
 * caller, escalation never happens by itself, and two tiers answering the same filters
 * are not cached as one result.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.fn();

// Spread the real module rather than replacing it: agentsApi imports more than `api`
// from this barrel, and a bare object mock makes those imports undefined at load time —
// which fails as a missing export on the MOCK, naming nothing about the real dependency.
vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<typeof import('@/shared/api')>('@/shared/api');
  return { ...actual, api: { ...actual.api, get: (...args: unknown[]) => get(...args) } };
});

const { listRecentInvocations, listRecentInvocationsTiered } = await import('../api/agentsApi');
const { agentInvocationHistoryKey } = await import('../hooks/useAgentInvocationHistory');

beforeEach(() => {
  get.mockReset();
});

describe('the tiered client', () => {
  it('returns the tier that answered', () => {
    get.mockResolvedValue({
      data: { items: [{ invocationId: 'i-1' }] },
      meta: { searchedTier: 'archive', coldQueryAvailable: true },
    });
    return listRecentInvocationsTiered().then((result) => {
      expect(result.meta?.searchedTier).toBe('archive');
      expect(result.data.items).toHaveLength(1);
    });
  });

  it('defaults to the instant view when the server reports no tier', async () => {
    // An older backend must render as the instant view rather than crashing on an
    // undefined read, and must report no deeper tier — the safe reading, since the UI
    // would otherwise offer an escalation the server may not serve.
    get.mockResolvedValue({ data: { items: [] } });
    const result = await listRecentInvocationsTiered();
    expect(result.meta?.searchedTier).toBe('hot');
    expect(result.meta?.coldQueryAvailable).toBeUndefined();
  });

  it('sends the requested tier', async () => {
    get.mockResolvedValue({ data: { items: [] }, meta: { searchedTier: 'recent' } });
    await listRecentInvocationsTiered({ tier: 'recent' });
    expect(get.mock.calls[0][0]).toContain('tier=recent');
  });

  it('sends the window bound so the list matches the selected range', async () => {
    get.mockResolvedValue({ data: { items: [] }, meta: { searchedTier: 'hot' } });
    await listRecentInvocationsTiered({ from: '2026-07-01T00:00:00.000Z', limit: 25 });
    const url = get.mock.calls[0][0] as string;
    expect(url).toContain('from=');
    expect(url).toContain('limit=25');
  });

  it('requests no tier by default, leaving the server default in force', async () => {
    // Escalation is deliberate. A client that always named a tier would make the
    // server's default unreachable and easy to diverge from.
    get.mockResolvedValue({ data: { items: [] }, meta: { searchedTier: 'hot' } });
    await listRecentInvocationsTiered();
    expect(get.mock.calls[0][0]).not.toContain('tier=');
  });

  it('tolerates a bare array', async () => {
    get.mockResolvedValue({ data: [{ invocationId: 'i-1' }] });
    expect((await listRecentInvocationsTiered()).data.items).toHaveLength(1);
  });

  it('tolerates an unexpected shape without throwing', async () => {
    // A list route that returns something unreadable should show an empty list, not
    // break the page it is embedded in.
    get.mockResolvedValue({ data: null });
    expect((await listRecentInvocationsTiered()).data.items).toEqual([]);
  });
});

describe('the untiered client still works', () => {
  it('returns a bare array so callers can filter safely', async () => {
    get.mockResolvedValue({
      data: { items: [{ invocationId: 'i-1' }] },
      meta: { searchedTier: 'hot' },
    });
    const rows = await listRecentInvocations();
    expect(Array.isArray(rows)).toBe(true);
    expect(rows).toHaveLength(1);
  });
});

describe('the query key', () => {
  it('includes the tier', () => {
    // Two tiers answering the same filters are DIFFERENT results. Caching them together
    // would show archive rows labelled as instant ones.
    const hot = JSON.stringify(agentInvocationHistoryKey({ limit: 50 }, 'hot'));
    const archive = JSON.stringify(agentInvocationHistoryKey({ limit: 50 }, 'archive'));
    expect(hot).not.toEqual(archive);
  });

  it('includes the filters', () => {
    const a = JSON.stringify(agentInvocationHistoryKey({ limit: 50 }, 'hot'));
    const b = JSON.stringify(agentInvocationHistoryKey({ limit: 10 }, 'hot'));
    expect(a).not.toEqual(b);
  });
});

describe('the paging contract the grid depends on', () => {
  /**
   * The client used to return `{ items, meta }` and drop `pagination` — the truncation bug
   * class `useCursorPages` documents. The grid's server mode reads `pagination.hasMore` to
   * decide whether to offer another page, so returning the envelope is load-bearing.
   */
  it('reports the resume cursor and hasMore from the envelope', async () => {
    get.mockResolvedValue({
      data: {
        items: [{ invocationId: 'i-1' }],
        pagination: { nextCursor: 'cur-1', hasMore: true, pageSize: 25 },
      },
      meta: { searchedTier: 'hot' },
    });
    const page = await listRecentInvocationsTiered();
    expect(page.data.pagination.nextCursor).toBe('cur-1');
    expect(page.data.pagination.hasMore).toBe(true);
  });

  it('defaults hasMore to FALSE when the backend omits it', async () => {
    // Guessing `true` would make the grid re-fetch the tail forever against a backend that
    // never reports the flag — a worse failure than simply not offering another page.
    get.mockResolvedValue({ data: { items: [{ invocationId: 'i-1' }] }, meta: {} });
    const page = await listRecentInvocationsTiered();
    expect(page.data.pagination.hasMore).toBe(false);
  });

  it('passes the cursor to the request when paging', async () => {
    get.mockResolvedValue({ data: { items: [] }, meta: {} });
    await listRecentInvocationsTiered({ cursor: 'cur-1' });
    expect(get).toHaveBeenCalledWith(expect.stringContaining('cursor=cur-1'));
  });
});
