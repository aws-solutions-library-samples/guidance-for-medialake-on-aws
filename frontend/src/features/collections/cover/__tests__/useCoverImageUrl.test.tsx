import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';

const m = vi.hoisted(() => ({ get: vi.fn() }));

vi.mock('@/shared/api', () => ({ api: { get: m.get } }));
vi.mock('@/utils/logger', () => ({ logger: { error: vi.fn(), warn: vi.fn(), info: vi.fn() } }));

import { useCoverImageUrl } from '../useCoverImageUrl';

const FAR = '2999-01-01T00:00:00Z';
const answer = (url: string) => Promise.resolve({ data: { url, expiresAt: FAR } });

beforeEach(() => {
  m.get.mockReset();
});
afterEach(() => vi.clearAllMocks());

describe('useCoverImageUrl', () => {
  it('looks the URL up through the api client without a leading slash', async () => {
    m.get.mockReturnValue(answer('https://store.example/one'));
    const { result } = renderHook(() =>
      useCoverImageUrl('/collections/c-1/cover/poster/image-url')
    );
    expect(result.current.isLoading).toBe(true);
    await waitFor(() => expect(result.current.url).toBe('https://store.example/one'));
    expect(m.get).toHaveBeenCalledWith(
      'collections/c-1/cover/poster/image-url',
      expect.objectContaining({ signal: expect.any(AbortSignal) })
    );
  });

  it('follows the path when it changes', async () => {
    m.get.mockImplementation((path: string) =>
      answer(path.includes('banner') ? 'https://store.example/b' : 'https://store.example/p')
    );
    const { result, rerender } = renderHook(({ path }) => useCoverImageUrl(path), {
      initialProps: { path: '/collections/c-1/cover/poster/image-url' },
    });
    await waitFor(() => expect(result.current.url).toBe('https://store.example/p'));
    rerender({ path: '/collections/c-1/cover/banner/image-url' });
    await waitFor(() => expect(result.current.url).toBe('https://store.example/b'));
  });

  it('reports an error and no URL when the lookup fails', async () => {
    m.get.mockReturnValue(Promise.reject(new Error('403')));
    const { result } = renderHook(() =>
      useCoverImageUrl('/collections/c-1/cover/poster/image-url')
    );
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.url).toBeNull();
  });

  it('does nothing without a path', () => {
    const { result } = renderHook(() => useCoverImageUrl(null));
    expect(result.current).toEqual({ url: null, isLoading: false, isError: false });
    expect(m.get).not.toHaveBeenCalled();
  });
});
