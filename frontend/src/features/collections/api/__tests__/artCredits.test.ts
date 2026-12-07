/**
 * The cover-art credits read must walk the cursor, and admit when it stops.
 *
 * The server read is a bounded scan that returns `data.pagination.nextCursor`.
 * Reading only the first page capped the register at one page while presenting it
 * as the whole thing — and this register exists to state what licensed material the
 * tenant displays, so under-reporting is the one error that defeats its purpose.
 *
 * The walk is bounded because it runs on a click: an unbounded loop over a
 * pathological tenant would hang the page with no way out. So the two properties
 * that matter are "it keeps going" and "it says when it stopped early".
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const m = vi.hoisted(() => ({ get: vi.fn() }));

vi.mock('@/shared/api', () => ({
  api: { get: m.get, post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
  createResourceHooks: () => ({}),
  createQueryKeys: (name: string) => ({ all: [name] as const, lists: () => [name, 'list'] }),
}));

import { ART_CREDIT_MAX_PAGES, useCollectionArtCredits } from '../index';

/**
 * Get at the hook's queryFn without a React renderer.
 *
 * `useQuery` is mocked to return its config, so the hook is a plain function here
 * and the queryFn — where the page walk actually lives — is directly callable.
 * Named with a `use` prefix because `react-hooks/rules-of-hooks` reasonably
 * refuses a bare function that calls a hook, and this one genuinely is a hook
 * wrapper even though no component renders it.
 */
function useCreditsQueryFn(attributedOnly = true) {
  const config = useCollectionArtCredits({ attributedOnly }) as unknown as {
    queryFn: () => Promise<{ items: unknown[]; hasMore: boolean }>;
  };
  return config.queryFn();
}

const runQueryFn = useCreditsQueryFn;

/** One page of the real envelope shape (`paginated_response`). */
function page(ids: string[], nextCursor: string | null) {
  return {
    data: {
      items: ids.map((id) => ({ collectionId: id, slot: 'poster', mediaPath: `/media/${id}` })),
      pagination: { nextCursor, hasMore: nextCursor !== null },
    },
  };
}

// The hook calls useQuery; stub it to hand back the config so the queryFn is
// directly callable. Testing the queryFn is the point — the walk lives there.
vi.mock('@tanstack/react-query', () => ({
  useQuery: (config: unknown) => config,
  useMutation: () => ({}),
  useQueryClient: () => ({ invalidateQueries: vi.fn(), prefetchQuery: vi.fn() }),
}));

describe('useCollectionArtCredits', () => {
  beforeEach(() => {
    m.get.mockReset();
  });

  it('follows the cursor across pages and concatenates them', async () => {
    m.get
      .mockResolvedValueOnce(page(['c-1'], 'CUR1'))
      .mockResolvedValueOnce(page(['c-2'], 'CUR2'))
      .mockResolvedValueOnce(page(['c-3'], null));

    const result = await runQueryFn();

    expect(m.get).toHaveBeenCalledTimes(3);
    expect(result.items).toHaveLength(3);
    expect(result.hasMore).toBe(false);
  });

  it('passes the cursor back on each subsequent request', async () => {
    m.get.mockResolvedValueOnce(page(['c-1'], 'CUR1')).mockResolvedValueOnce(page(['c-2'], null));

    await runQueryFn();

    // First call carries no cursor; the second carries the one just returned.
    expect(m.get.mock.calls[0][0]).not.toContain('cursor=');
    expect(m.get.mock.calls[1][0]).toContain('cursor=CUR1');
  });

  it('stops at the page bound and reports the register as incomplete', async () => {
    // Every page keeps offering another cursor — the pathological tenant.
    m.get.mockResolvedValue(page(['c-x'], 'ALWAYS'));

    const result = await runQueryFn();

    expect(m.get).toHaveBeenCalledTimes(ART_CREDIT_MAX_PAGES);
    expect(result.hasMore).toBe(true);
  });

  it('carries the attributedOnly filter on every page', async () => {
    m.get.mockResolvedValueOnce(page(['c-1'], 'CUR1')).mockResolvedValueOnce(page(['c-2'], null));

    await runQueryFn(false);

    for (const call of m.get.mock.calls) {
      expect(call[0]).toContain('attributedOnly=false');
    }
  });

  it('tolerates a page with no items or no pagination block', async () => {
    // A defensive read: a malformed page must end the walk, not throw inside a
    // register the operator is relying on.
    m.get.mockResolvedValueOnce({ data: {} });

    const result = await runQueryFn();

    expect(result.items).toEqual([]);
    expect(result.hasMore).toBe(false);
  });
});
