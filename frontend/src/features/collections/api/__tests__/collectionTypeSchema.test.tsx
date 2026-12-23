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

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    {children}
  </QueryClientProvider>
);

beforeEach(() => vi.clearAllMocks());

describe('useCollectionTypeSchema', () => {
  it('reads the schema of the newest live major, with no major parameter', async () => {
    m.get.mockResolvedValue({ data: { typeId: 'voice', schema: { type: 'object' } } });
    const { result } = renderHook(() => useCollectionTypeSchema('voice'), { wrapper });
    await waitFor(() => expect(result.current.data?.typeId).toBe('voice'));
    expect(m.get).toHaveBeenCalledWith('collection-types/voice/schema', expect.anything());
  });

  it('does not fetch without a type', () => {
    renderHook(() => useCollectionTypeSchema(null), { wrapper });
    expect(m.get).not.toHaveBeenCalled();
  });
});
