import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const m = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (url: string, options?: unknown) => m.get(url, options),
      post: (url: string, body?: unknown) => m.post(url, body),
    },
  };
});

import { useCollectionTypeSchema } from '../collectionTypes';
import { useUpgradeCollectionType } from '../collections';

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    {children}
  </QueryClientProvider>
);

beforeEach(() => vi.clearAllMocks());

describe('useCollectionTypeSchema', () => {
  it('reads the type schema, with the major only when given', async () => {
    m.get.mockResolvedValue({ data: { typeId: 'voice', schema: { type: 'object' } } });
    const { result } = renderHook(() => useCollectionTypeSchema('voice'), { wrapper });
    await waitFor(() => expect(result.current.data?.typeId).toBe('voice'));
    expect(m.get).toHaveBeenCalledWith('collection-types/voice/schema', expect.anything());

    const second = renderHook(() => useCollectionTypeSchema('voice', 2), { wrapper });
    await waitFor(() => expect(second.result.current.isSuccess).toBe(true));
    expect(m.get).toHaveBeenLastCalledWith(
      'collection-types/voice/schema?major=2',
      expect.anything()
    );
  });

  it('does not fetch without a type', () => {
    renderHook(() => useCollectionTypeSchema(null), { wrapper });
    expect(m.get).not.toHaveBeenCalled();
  });
});

describe('useUpgradeCollectionType', () => {
  it('posts the target major and the expected version', async () => {
    m.post.mockResolvedValue({ data: { id: 'c-1', version: 5 } });
    const { result } = renderHook(() => useUpgradeCollectionType(), { wrapper });
    result.current.mutate({ id: 'c-1', major: 2, expectedVersion: 3 });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(m.post).toHaveBeenCalledWith('collections/c-1/upgrade-type', {
      major: 2,
      expectedVersion: 3,
    });
  });
});
