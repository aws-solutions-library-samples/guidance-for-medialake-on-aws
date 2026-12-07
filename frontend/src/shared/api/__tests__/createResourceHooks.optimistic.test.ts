/**
 * Resource Hooks — Optimistic List Cache (read-your-writes) Tests
 *
 * Exercises the create / update / delete mutation hooks produced by
 * createResourceHooks against a real QueryClient to verify the acting user
 * sees their own writes IMMEDIATELY in the list they are viewing, across BOTH
 * cache shapes (flat `useList` and infinite `useInfiniteList`), with rollback
 * on failure and a DELAYED reconcile that does not race the read-store
 * projection.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider, type InfiniteData } from '@tanstack/react-query';
import { createResourceHooks } from '@/shared/api/createResourceHooks';
import { createQueryKeys } from '@/shared/api/queryKeys';
import type { ApiListResponse, BaseEntity } from '@/shared/api/types';

// Mock the HTTP client and logger (same convention as sibling tests).
vi.mock('@/shared/api/apiClient', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';

interface Entity extends BaseEntity {
  id: string;
  name: string;
  type?: string;
}

interface EntityFilters {
  type?: string;
}

const RECONCILE_DELAY = 2500;

const entityKeys = createQueryKeys<EntityFilters>('entities');

const flatKey = (filters: EntityFilters = {}) => entityKeys.list(filters);
const infiniteListKey = (filters: EntityFilters = {}) =>
  [...entityKeys.list(filters), 'infinite'] as const;

function makeEntity(id: string, extra: Partial<Entity> = {}): Entity {
  return {
    id,
    name: `Entity ${id}`,
    tenantId: 't-1',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    ...extra,
  };
}

function makeInfinite(...pagesItems: Entity[][]): InfiniteData<ApiListResponse<Entity>> {
  return {
    pages: pagesItems.map((items, index) => ({
      data: {
        items,
        pagination: {
          nextCursor: index < pagesItems.length - 1 ? `cursor-${index}` : null,
          hasMore: index < pagesItems.length - 1,
          pageSize: 20,
        },
      },
    })),
    pageParams: pagesItems.map((_, index) => (index === 0 ? undefined : `cursor-${index - 1}`)),
  };
}

let queryClient: QueryClient;

function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client: queryClient }, children);
}

const hooks = createResourceHooks<Entity, Partial<Entity>, Partial<Entity>, EntityFilters>({
  name: 'Entity',
  basePath: 'entities',
  keys: entityKeys,
  reconcileDelayMs: RECONCILE_DELAY,
});

function getInfinite(filters: EntityFilters = {}) {
  return queryClient.getQueryData(infiniteListKey(filters)) as
    InfiniteData<ApiListResponse<Entity>> | undefined;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers();
  queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
});

afterEach(() => {
  vi.useRealTimers();
  queryClient.clear();
});

describe('useCreate — read-your-writes insertion', () => {
  it('inserts the authoritative entity at the top of an infinite list immediately', async () => {
    queryClient.setQueryData(infiniteListKey(), makeInfinite([makeEntity('1'), makeEntity('2')]));

    const created = makeEntity('99', { name: 'Just Created' });
    vi.mocked(api.post).mockResolvedValue({ data: created } as never);
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    const { result } = renderHook(() => hooks.useCreate(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ name: 'Just Created' });
    });

    // Appears immediately, at the top, among existing rows.
    const page0 = getInfinite()!.pages[0].data.items;
    expect(page0.map((e) => e.id)).toEqual(['99', '1', '2']);

    // No immediate invalidate (that would race the lagging read store).
    expect(invalidateSpy).not.toHaveBeenCalled();
  });

  it('inserts into a flat (useList) cache as well', async () => {
    queryClient.setQueryData(flatKey(), [makeEntity('1')]);
    const created = makeEntity('2');
    vi.mocked(api.post).mockResolvedValue({ data: created } as never);

    const { result } = renderHook(() => hooks.useCreate(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ name: 'Entity 2' });
    });

    expect((queryClient.getQueryData(flatKey()) as Entity[]).map((e) => e.id)).toEqual(['2', '1']);
  });

  it('reconciles with the server only after the projection SLA delay', async () => {
    queryClient.setQueryData(infiniteListKey(), makeInfinite([makeEntity('1')]));
    vi.mocked(api.post).mockResolvedValue({ data: makeEntity('2') } as never);
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    const { result } = renderHook(() => hooks.useCreate(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ name: 'Entity 2' });
    });

    expect(invalidateSpy).not.toHaveBeenCalled();
    await act(async () => {
      vi.advanceTimersByTime(RECONCILE_DELAY);
    });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: entityKeys.lists() });
  });

  it('does not match-block a new entity into a non-matching filtered view', async () => {
    queryClient.setQueryData(infiniteListKey({ type: 'person' }), makeInfinite([]));
    queryClient.setQueryData(infiniteListKey({ type: 'organization' }), makeInfinite([]));
    vi.mocked(api.post).mockResolvedValue({
      data: makeEntity('p1', { type: 'person' }),
    } as never);

    const { result } = renderHook(() => hooks.useCreate(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ name: 'P', type: 'person' });
    });

    expect(getInfinite({ type: 'person' })!.pages[0].data.items.map((e) => e.id)).toEqual(['p1']);
    expect(getInfinite({ type: 'organization' })!.pages[0].data.items).toEqual([]);
  });

  it('does not insert when the create request fails', async () => {
    queryClient.setQueryData(infiniteListKey(), makeInfinite([makeEntity('1')]));
    vi.mocked(api.post).mockRejectedValue(new Error('boom'));

    const { result } = renderHook(() => hooks.useCreate(), { wrapper });
    await act(async () => {
      await expect(result.current.mutateAsync({ name: 'X' })).rejects.toThrow();
    });

    expect(getInfinite()!.pages[0].data.items.map((e) => e.id)).toEqual(['1']);
  });
});

describe('useDelete — optimistic removal across both shapes', () => {
  it('removes the row from an infinite list immediately', async () => {
    queryClient.setQueryData(
      infiniteListKey(),
      makeInfinite([makeEntity('1'), makeEntity('2')], [makeEntity('3')])
    );
    vi.mocked(api.delete).mockResolvedValue(undefined as never);

    const { result } = renderHook(() => hooks.useDelete(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync('2');
    });

    const data = getInfinite()!;
    expect(data.pages[0].data.items.map((e) => e.id)).toEqual(['1']);
    expect(data.pages[1].data.items.map((e) => e.id)).toEqual(['3']);
  });

  it('removes the row from a flat list immediately', async () => {
    queryClient.setQueryData(flatKey(), [makeEntity('1'), makeEntity('2')]);
    vi.mocked(api.delete).mockResolvedValue(undefined as never);

    const { result } = renderHook(() => hooks.useDelete(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync('1');
    });

    expect((queryClient.getQueryData(flatKey()) as Entity[]).map((e) => e.id)).toEqual(['2']);
  });

  it('rolls back the removal when the delete request fails', async () => {
    queryClient.setQueryData(infiniteListKey(), makeInfinite([makeEntity('1'), makeEntity('2')]));
    vi.mocked(api.delete).mockRejectedValue(new Error('nope'));

    const { result } = renderHook(() => hooks.useDelete(), { wrapper });
    await act(async () => {
      await expect(result.current.mutateAsync('2')).rejects.toThrow();
    });

    // Restored to original
    expect(getInfinite()!.pages[0].data.items.map((e) => e.id)).toEqual(['1', '2']);
  });

  it('reconciles after the delay rather than immediately (avoids reappear)', async () => {
    queryClient.setQueryData(flatKey(), [makeEntity('1')]);
    vi.mocked(api.delete).mockResolvedValue(undefined as never);
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    const { result } = renderHook(() => hooks.useDelete(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync('1');
    });

    expect(invalidateSpy).not.toHaveBeenCalled();
    await act(async () => {
      vi.advanceTimersByTime(RECONCILE_DELAY);
    });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: entityKeys.lists() });
  });
});

describe('useUpdate — in-place list patch with rollback', () => {
  it('patches matching rows in an infinite list immediately, then with the authoritative entity', async () => {
    queryClient.setQueryData(
      infiniteListKey(),
      makeInfinite([makeEntity('1', { name: 'Old' }), makeEntity('2')])
    );
    const server = makeEntity('1', { name: 'Server Name' });
    vi.mocked(api.patch).mockResolvedValue({ data: server } as never);

    const { result } = renderHook(() => hooks.useUpdate(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ id: '1', data: { name: 'Server Name' } });
    });

    const items = getInfinite()!.pages[0].data.items;
    expect(items[0].name).toBe('Server Name');
    expect(items[1].id).toBe('2');
  });

  it('rolls back the optimistic list patch on failure', async () => {
    queryClient.setQueryData(infiniteListKey(), makeInfinite([makeEntity('1', { name: 'Old' })]));
    vi.mocked(api.patch).mockRejectedValue(new Error('fail'));

    const { result } = renderHook(() => hooks.useUpdate(), { wrapper });
    await act(async () => {
      await expect(
        result.current.mutateAsync({ id: '1', data: { name: 'New' } })
      ).rejects.toThrow();
    });

    expect(getInfinite()!.pages[0].data.items[0].name).toBe('Old');
  });
});

describe('optimisticUpdates: false — falls back to immediate invalidate', () => {
  const eagerHooks = createResourceHooks<Entity, Partial<Entity>, Partial<Entity>, EntityFilters>({
    name: 'EagerEntity',
    basePath: 'entities',
    keys: entityKeys,
    optimisticUpdates: false,
  });

  it('invalidates lists immediately on create instead of inserting', async () => {
    queryClient.setQueryData(infiniteListKey(), makeInfinite([makeEntity('1')]));
    vi.mocked(api.post).mockResolvedValue({ data: makeEntity('2') } as never);
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    const { result } = renderHook(() => eagerHooks.useCreate(), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ name: 'Entity 2' });
    });

    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: entityKeys.lists() });
    // No optimistic insert performed.
    expect(getInfinite()!.pages[0].data.items.map((e) => e.id)).toEqual(['1']);
  });
});
