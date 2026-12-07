/**
 * Resource hooks must hand React Query's abort `signal` to the API client.
 *
 * Without it, a sort or filter change while a list request is in flight let the
 * superseded request run to completion (server pays for a page nobody observes,
 * and it lands in the cache under the old key). With it, the key change aborts
 * the previous request.
 */
import { createElement, type ReactNode } from 'react';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';

const seen: Array<{ url: string; signal?: AbortSignal }> = [];
vi.mock('@/shared/api/apiClient', () => ({
  api: {
    get: vi.fn((url: string, options?: { signal?: AbortSignal }) => {
      seen.push({ url, signal: options?.signal });
      return new Promise((resolve, reject) => {
        const done = () =>
          resolve({ data: { items: [], pagination: { nextCursor: null, hasMore: false } } });
        const t = setTimeout(done, 200);
        options?.signal?.addEventListener('abort', () => {
          clearTimeout(t);
          reject(new DOMException('aborted', 'AbortError'));
        });
      });
    }),
    post: vi.fn(),
    patch: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
  },
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { createResourceHooks } from '../createResourceHooks';
import { createQueryKeys } from '../queryKeys';

type Row = { id: string; tenantId: string; createdAt: string; updatedAt: string };
const keys = createQueryKeys<{ sort?: string }>('things');
const hooks = createResourceHooks<Row, Partial<Row>, Partial<Row>, { sort?: string }>({
  name: 'Thing',
  basePath: 'things',
  keys,
  keyField: 'id',
});

function wrapperFor(client: QueryClient) {
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
}

describe('createResourceHooks abort signal', () => {
  it('passes a signal to list requests and aborts the superseded one on a key change', async () => {
    seen.length = 0;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { rerender } = renderHook((p: { sort: string }) => hooks.useList({ sort: p.sort }), {
      wrapper: wrapperFor(client),
      initialProps: { sort: 'a' },
    });
    await waitFor(() => expect(seen.length).toBe(1));
    expect(seen[0].signal).toBeInstanceOf(AbortSignal);
    rerender({ sort: 'b' });
    await waitFor(() => expect(seen.length).toBe(2));
    await waitFor(() => expect(seen[0].signal?.aborted).toBe(true));
    expect(seen[1].signal?.aborted).toBe(false);
  });

  it('passes a signal to infinite list requests', async () => {
    seen.length = 0;
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderHook(() => hooks.useInfiniteList({ sort: 'a' }), { wrapper: wrapperFor(client) });
    await waitFor(() => expect(seen.length).toBe(1));
    expect(seen[0].signal).toBeInstanceOf(AbortSignal);
  });
});
