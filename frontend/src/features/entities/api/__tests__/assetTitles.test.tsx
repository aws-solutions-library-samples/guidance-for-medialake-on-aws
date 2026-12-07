import { describe, expect, it, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const get = vi.fn();
vi.mock('@/shared/api', () => ({ api: { get: (...a: unknown[]) => get(...a) } }));

import { MAX_ASSET_TITLE_LOOKUPS, useAssetTitles } from '../assetTitles';

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

describe('useAssetTitles', () => {
  beforeEach(() => get.mockReset());

  it('maps each distinct asset id to its title, one read each', async () => {
    get.mockImplementation(async (url: string) => ({
      data: { title: String(url).endsWith('a-1') ? 'Markets 0827' : 'The Briefing' },
    }));
    const { result } = renderHook(() => useAssetTitles(['a-1', 'a-2', 'a-1']), {
      wrapper: wrapper(),
    });
    await waitFor(() =>
      expect(result.current).toEqual({ 'a-1': 'Markets 0827', 'a-2': 'The Briefing' })
    );
    expect(get).toHaveBeenCalledTimes(2);
  });

  it('leaves an asset out when its read fails or has no title', async () => {
    get.mockImplementation(async (url: string) => {
      if (String(url).endsWith('gone')) throw new Error('403');
      return { data: { title: '  ' } };
    });
    const { result } = renderHook(() => useAssetTitles(['gone', 'blank']), { wrapper: wrapper() });
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    expect(result.current).toEqual({});
  });

  it('bounds the lookups per page and skips empty ids', async () => {
    get.mockResolvedValue({ data: { title: 't' } });
    const ids = ['', ...Array.from({ length: 40 }, (_, i) => `a-${i}`)];
    renderHook(() => useAssetTitles(ids), { wrapper: wrapper() });
    await waitFor(() => expect(get).toHaveBeenCalledTimes(MAX_ASSET_TITLE_LOOKUPS));
  });
});
