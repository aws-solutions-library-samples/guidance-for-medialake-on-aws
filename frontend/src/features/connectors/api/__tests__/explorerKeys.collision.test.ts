/**
 * Explorer browse — the plain and infinite queries must not share a cache entry.
 *
 * Both hooks built `connectorExplorerKeys.browse(id, params)`. TanStack stores
 * ONE value per key, so whichever mounted second read the other's shape: the
 * Explorer's infinite list expects `{ pages, pageParams }` and would find a bare
 * `ExplorerListing` (and vice versa). Latent today — only the infinite hook is
 * mounted — but nothing in the type system stops a second consumer.
 */
import { createElement, type ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api/apiClient', () => ({
  api: {
    get: vi.fn(async () => ({ data: { folders: [], objects: [], hasMore: false } })),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { useExplorerObjects, useExplorerObjectsInfinite } from '@/features/connectors/api';

describe('explorer browse cache keys', () => {
  it('keeps the infinite shape when the plain hook is mounted for the same params', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children);

    const plain = renderHook(() => useExplorerObjects('c-1', { prefix: 'a/' }), { wrapper });
    await waitFor(() => expect(plain.result.current.isSuccess).toBe(true));

    const infinite = renderHook(() => useExplorerObjectsInfinite('c-1', { prefix: 'a/' }), {
      wrapper,
    });
    await waitFor(() => expect(infinite.result.current.isSuccess).toBe(true));

    expect(Array.isArray(infinite.result.current.data?.pages)).toBe(true);
    expect(plain.result.current.data).not.toHaveProperty('pages');
  });
});
