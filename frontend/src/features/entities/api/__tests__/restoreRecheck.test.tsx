import type React from 'react';
import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mockPost = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, post: (...a: unknown[]) => mockPost(...a) } };
});

import { RESTORE_RECHECK_MS, useRestoreEntities } from '../lifecycle';

beforeEach(() => {
  vi.useFakeTimers();
  mockPost.mockResolvedValue({ data: {} });
});
afterEach(() => vi.useRealTimers());

describe('restore', () => {
  it('reads browse and its counts again after the projection has caught up', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const spy = vi.spyOn(client, 'invalidateQueries');
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => useRestoreEntities(), { wrapper });

    await act(async () => {
      await result.current.mutateAsync(['e1']);
    });
    const facetReads = () =>
      spy.mock.calls.filter(([f]) => JSON.stringify(f?.queryKey ?? '').includes('facets')).length;
    const immediately = facetReads();
    expect(immediately).toBeGreaterThan(0);

    await act(async () => {
      vi.advanceTimersByTime(RESTORE_RECHECK_MS[RESTORE_RECHECK_MS.length - 1]);
    });
    expect(facetReads()).toBe(immediately + RESTORE_RECHECK_MS.length);
  });
});
