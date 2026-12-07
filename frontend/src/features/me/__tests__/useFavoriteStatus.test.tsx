/**
 * Hearts answer for the items on screen, not for the first page of favorites.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), delete: vi.fn() }));
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api,
}));

import { chunkIds, useFavoriteStatus } from '../hooks/useFavoriteStatus';
import { useAddFavorite, useRemoveFavorite } from '../api/meHooks';

/** The server: favorites are 'asset' items whose number is odd. */
function serve(url: string) {
  const params = new URL(url, 'http://x').searchParams;
  const ids = (params.get('itemIds') ?? '').split(',');
  const items = ids
    .filter((id) => Number(id.split('-')[1]) % 2 === 1)
    .map((itemId) => ({ favoriteId: `f-${itemId}`, itemId, itemType: 'asset', addedAt: '' }));
  return Promise.resolve({ data: { items, pagination: { hasMore: false } } });
}

let client: QueryClient;
function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  api.get.mockReset().mockImplementation(serve);
  api.post.mockReset();
  api.delete.mockReset().mockResolvedValue(undefined);
});

describe('chunkIds', () => {
  it('dedupes, drops blanks and keeps arrival order in chunks of 100', () => {
    const ids = [...Array.from({ length: 250 }, (_, n) => `a-${n}`), 'a-0', ''];
    const chunks = chunkIds(ids);
    expect(chunks.map((c) => c.length)).toEqual([100, 100, 50]);
    expect(chunks[0][0]).toBe('a-0');
  });

  it('keeps each lookup under the query-string budget for long entity ids', () => {
    // 50 of these were one 403 from the CloudFront WAF on a test deployment.
    const ids = Array.from(
      { length: 50 },
      (_, n) => `entity-${String(n).padStart(8, '0')}-03ec-57d9-af07-600c54154b14`
    );
    const chunks = chunkIds(ids);
    expect(chunks.length).toBeGreaterThan(1);
    expect(chunks.flat()).toEqual(ids);
    for (const chunk of chunks) {
      expect(encodeURIComponent(chunk.join(',')).length).toBeLessThanOrEqual(1500);
    }
  });

  it('never splits below one id, even when a single id is over budget', () => {
    const huge = 'x'.repeat(2000);
    expect(chunkIds([huge, 'a', 'b'])).toEqual([[huge], ['a', 'b']]);
  });
});

describe('useFavoriteStatus', () => {
  it('knows every item on screen, however many favorites there are', async () => {
    const ids = Array.from({ length: 230 }, (_, n) => `a-${n}`);
    const { result } = renderHook(() => useFavoriteStatus('asset', ids), { wrapper });

    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(api.get).toHaveBeenCalledTimes(3);
    expect(result.current.isFavorite('a-1')).toBe(true);
    expect(result.current.isFavorite('a-229')).toBe(true);
    expect(result.current.isFavorite('a-228')).toBe(false);
    expect(result.current.favoriteIds.size).toBe(115);
  });

  it('asks the server about exactly those ids', async () => {
    renderHook(() => useFavoriteStatus('asset', ['a-1', 'a-2']), { wrapper });
    await waitFor(() => expect(api.get).toHaveBeenCalled());
    const url = new URL(api.get.mock.calls[0][0], 'http://x');
    expect(url.pathname).toBe('/me/favorites');
    expect(url.searchParams.get('itemType')).toBe('asset');
    expect(url.searchParams.get('itemIds')).toBe('a-1,a-2');
  });

  it('refetches only the last chunk when the list grows', async () => {
    const first = Array.from({ length: 150 }, (_, n) => `a-${n}`);
    const { result, rerender } = renderHook(({ ids }) => useFavoriteStatus('asset', ids), {
      wrapper,
      initialProps: { ids: first },
    });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(api.get).toHaveBeenCalledTimes(2);

    rerender({ ids: [...first, 'a-151'] });
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(result.current.isFavorite('a-151')).toBe(true));
    // The grown chunk kept its hearts while it refetched.
    expect(result.current.isFavorite('a-101')).toBe(true);
  });

  it('asks nothing when no items are shown', () => {
    const { result } = renderHook(() => useFavoriteStatus('asset', []), { wrapper });
    expect(api.get).not.toHaveBeenCalled();
    expect(result.current.isFavorite('a-1')).toBe(false);
  });

  it('shows a new favorite and a removal at once', async () => {
    const { result } = renderHook(
      () => ({
        status: useFavoriteStatus('asset', ['a-2', 'a-3']),
        add: useAddFavorite(),
        remove: useRemoveFavorite(),
      }),
      { wrapper }
    );
    await waitFor(() => expect(result.current.status.isLoading).toBe(false));
    expect(result.current.status.isFavorite('a-2')).toBe(false);

    api.post.mockResolvedValueOnce({
      data: { favoriteId: 'f-a-2', itemId: 'a-2', itemType: 'asset', addedAt: '' },
    });
    await act(() => result.current.add.mutateAsync({ itemId: 'a-2', itemType: 'asset' }));
    await waitFor(() => expect(result.current.status.isFavorite('a-2')).toBe(true));

    await act(() => result.current.remove.mutateAsync({ itemId: 'a-3', itemType: 'asset' }));
    await waitFor(() => expect(result.current.status.isFavorite('a-3')).toBe(false));
  });
});

describe('useFavoriteStatus while answering', () => {
  it('reports an item unknown until its lookup answers', async () => {
    let release: () => void = () => {};
    api.get.mockImplementationOnce((url: string) =>
      new Promise((resolve) => {
        release = () => resolve(serve(url));
      }).then((r) => r)
    );
    const { result } = renderHook(() => useFavoriteStatus('asset', ['a-1', 'a-2']), { wrapper });
    expect(result.current.isKnown('a-1')).toBe(false);
    expect(result.current.isKnown('a-2')).toBe(false);

    await act(async () => release());
    await waitFor(() => expect(result.current.isKnown('a-2')).toBe(true));
    expect(result.current.isFavorite('a-1')).toBe(true);
    expect(result.current.isFavorite('a-2')).toBe(false);
  });

  it('keeps known favorites known while a grown chunk reloads', async () => {
    const first = ['a-1', 'a-2'];
    const { result, rerender } = renderHook(({ ids }) => useFavoriteStatus('asset', ids), {
      wrapper,
      initialProps: { ids: first },
    });
    await waitFor(() => expect(result.current.isKnown('a-2')).toBe(true));

    api.get.mockImplementationOnce(() => new Promise(() => {}));
    rerender({ ids: [...first, 'a-3'] });
    expect(result.current.isKnown('a-1')).toBe(true); // a favorite: still a fact
    expect(result.current.isKnown('a-3')).toBe(false);
  });
});

describe('useFavoriteStatus on first results', () => {
  it('shows a favorite the cache already holds before the lookup answers', () => {
    client.setQueryData(
      ['me-favorites', 'list', {}],
      [{ favoriteId: 'f-9', itemId: 'a-9', itemType: 'asset', addedAt: '' }]
    );
    api.get.mockImplementation(() => new Promise(() => {}));
    const { result } = renderHook(() => useFavoriteStatus('asset', ['a-9', 'a-10']), { wrapper });
    expect(result.current.isFavorite('a-9')).toBe(true);
    expect(result.current.isKnown('a-9')).toBe(true);
    expect(result.current.isKnown('a-10')).toBe(false);
    expect(result.current.isLoading).toBe(true);
  });
});
