/**
 * `listAgentNames` — the id → name lookup behind the usage rollup.
 *
 * It exists because `listAgents()` returns ONE page and the server clamps
 * `pageSize` to 100. The rollup used the single-page call, so on a tenant with
 * more agents than one page every agent past the first rendered as its raw id —
 * which defeats the stated purpose of the panel, naming the spend.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';

const get = vi.fn();
vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<typeof import('@/shared/api')>('@/shared/api');
  return { ...actual, api: { get: (...args: unknown[]) => get(...args) } };
});

const { listAgentNames } = await import('../api/agentsApi');

/** One page of the paginated envelope the endpoint returns. */
function page(items: Array<[string, string]>, nextCursor: string | null) {
  return {
    data: {
      items: items.map(([id, displayName]) => ({ id, displayName })),
      pagination: { nextCursor, hasMore: nextCursor !== null, pageSize: 100 },
    },
  };
}

beforeEach(() => {
  get.mockReset();
});

describe('listAgentNames', () => {
  it('follows the cursor across pages', async () => {
    get
      .mockResolvedValueOnce(page([['a', 'Agent A']], 'cur-1'))
      .mockResolvedValueOnce(page([['b', 'Agent B']], 'cur-2'))
      .mockResolvedValueOnce(page([['c', 'Agent C']], null));

    const names = await listAgentNames();

    expect(names.get('a')).toBe('Agent A');
    expect(names.get('c')).toBe('Agent C');
    expect(names.size).toBe(3);
    expect(get).toHaveBeenCalledTimes(3);
  });

  it('asks for the largest page the server allows', async () => {
    get.mockResolvedValue(page([['a', 'Agent A']], null));
    await listAgentNames();
    // 100 is the server's clamp (list_agents.py), so anything smaller means more
    // round trips for no reason.
    expect(String(get.mock.calls[0][0])).toContain('pageSize=100');
  });

  it('passes the cursor it was given, not a page number', async () => {
    get
      .mockResolvedValueOnce(page([['a', 'Agent A']], 'cur-1'))
      .mockResolvedValueOnce(page([['b', 'Agent B']], null));

    await listAgentNames();

    expect(String(get.mock.calls[0][0])).not.toContain('cursor=');
    expect(String(get.mock.calls[1][0])).toContain('cursor=cur-1');
  });

  it('stops at a page bound rather than looping forever', async () => {
    // A server that always returns a cursor must degrade to raw ids for the tail,
    // not hang the panel.
    get.mockResolvedValue(page([['a', 'Agent A']], 'always-more'));

    const names = await listAgentNames();

    expect(names.size).toBe(1);
    expect(get.mock.calls.length).toBeLessThanOrEqual(20);
  });

  it('returns an empty map when the tenant has no agents', async () => {
    get.mockResolvedValue(page([], null));
    expect((await listAgentNames()).size).toBe(0);
  });
});
