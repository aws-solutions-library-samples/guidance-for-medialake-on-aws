/**
 * Nested Resource Hooks — Optimistic List Cache (read-your-writes) Tests
 *
 * Verifies the same read-your-writes behavior on the parent-scoped nested hook
 * factory: create inserts the authoritative entity into the parent's list
 * cache (both shapes), delete removes across shapes with rollback, and consumer
 * callbacks are forwarded (not overridden) now that factory logic always runs.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider, type InfiniteData } from '@tanstack/react-query';
import {
  createNestedResourceHooks,
  createNestedQueryKeys,
} from '@/shared/api/createNestedResourceHooks';
import type { ApiListResponse, BaseEntity } from '@/shared/api/types';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';

interface Message extends BaseEntity {
  id: string;
  content: string;
}

const PARENT = 'sess-1';
const RECONCILE_DELAY = 2500;
const messageKeys = createNestedQueryKeys('messages', 'chats');

const infiniteListKey = () => [...messageKeys.list(PARENT, {}), 'infinite'] as const;

function makeMessage(id: string, extra: Partial<Message> = {}): Message {
  return {
    id,
    content: `msg ${id}`,
    tenantId: 't-1',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    ...extra,
  };
}

function makeInfinite(...pagesItems: Message[][]): InfiniteData<ApiListResponse<Message>> {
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

const hooks = createNestedResourceHooks<Message, Partial<Message>, Partial<Message>>({
  name: 'Message',
  parentPath: 'chats',
  resourcePath: 'messages',
  keys: messageKeys,
  reconcileDelayMs: RECONCILE_DELAY,
});

function getInfinite() {
  return queryClient.getQueryData(infiniteListKey()) as
    InfiniteData<ApiListResponse<Message>> | undefined;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers();
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
});

afterEach(() => {
  vi.useRealTimers();
  queryClient.clear();
});

describe('nested useCreate — read-your-writes insertion', () => {
  it('inserts the authoritative entity into the parent-scoped infinite list', async () => {
    queryClient.setQueryData(infiniteListKey(), makeInfinite([makeMessage('1')]));
    const created = makeMessage('99', { content: 'hello' });
    vi.mocked(api.post).mockResolvedValue({ data: created } as never);
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    const { result } = renderHook(() => hooks.useCreate(PARENT), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ content: 'hello' });
    });

    expect(getInfinite()!.pages[0].data.items.map((m) => m.id)).toEqual(['99', '1']);
    expect(invalidateSpy).not.toHaveBeenCalled();
  });

  it('forwards a consumer-provided onSuccess (no longer overridden)', async () => {
    queryClient.setQueryData(infiniteListKey(), makeInfinite([]));
    vi.mocked(api.post).mockResolvedValue({ data: makeMessage('1') } as never);
    const consumerOnSuccess = vi.fn();

    const { result } = renderHook(() => hooks.useCreate(PARENT, { onSuccess: consumerOnSuccess }), {
      wrapper,
    });
    await act(async () => {
      await result.current.mutateAsync({ content: 'x' });
    });

    // Factory still inserted AND the consumer callback ran.
    expect(getInfinite()!.pages[0].data.items.map((m) => m.id)).toEqual(['1']);
    expect(consumerOnSuccess).toHaveBeenCalledTimes(1);
  });

  it('reconciles after the projection SLA delay', async () => {
    queryClient.setQueryData(infiniteListKey(), makeInfinite([makeMessage('1')]));
    vi.mocked(api.post).mockResolvedValue({ data: makeMessage('2') } as never);
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    const { result } = renderHook(() => hooks.useCreate(PARENT), { wrapper });
    await act(async () => {
      await result.current.mutateAsync({ content: 'y' });
    });

    expect(invalidateSpy).not.toHaveBeenCalled();
    await act(async () => {
      vi.advanceTimersByTime(RECONCILE_DELAY);
    });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: messageKeys.lists(PARENT) });
  });
});

describe('nested useDelete — optimistic removal + rollback', () => {
  it('removes from the parent-scoped infinite list immediately', async () => {
    queryClient.setQueryData(infiniteListKey(), makeInfinite([makeMessage('1'), makeMessage('2')]));
    vi.mocked(api.delete).mockResolvedValue(undefined as never);

    const { result } = renderHook(() => hooks.useDelete(PARENT), { wrapper });
    await act(async () => {
      await result.current.mutateAsync('1');
    });

    expect(getInfinite()!.pages[0].data.items.map((m) => m.id)).toEqual(['2']);
  });

  it('rolls back on delete failure', async () => {
    queryClient.setQueryData(infiniteListKey(), makeInfinite([makeMessage('1'), makeMessage('2')]));
    vi.mocked(api.delete).mockRejectedValue(new Error('nope'));

    const { result } = renderHook(() => hooks.useDelete(PARENT), { wrapper });
    await act(async () => {
      await expect(result.current.mutateAsync('1')).rejects.toThrow();
    });

    expect(getInfinite()!.pages[0].data.items.map((m) => m.id)).toEqual(['1', '2']);
  });
});
