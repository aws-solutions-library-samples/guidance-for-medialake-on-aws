/**
 * `useDeleteSpacePreference`: deletes any one item by key; an absent item is not an error; the
 * cache then says absent and the Space's lists are refreshed (retest P01, P02).
 */
import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const del = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, delete: del } };
});

import { ApiError } from '@/shared/api';
import { useDeleteSpacePreference } from '../preferences';

const apiError = (status: number) =>
  new ApiError({
    status,
    error: { code: status === 404 ? 'NOT_FOUND' : 'INTERNAL_ERROR', message: 'x' },
  } as never);

let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);

beforeEach(() => {
  del.mockReset();
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
});

const itemKey = ['space-preferences', 'item', 'agents', 'tabs:s1'];

describe('useDeleteSpacePreference', () => {
  it('deletes the item by its encoded path and marks it absent in the cache', async () => {
    del.mockResolvedValue(undefined);
    const { result } = renderHook(() => useDeleteSpacePreference('agents'), { wrapper });
    await act(() => result.current('tabs:s1'));
    expect(del).toHaveBeenCalledWith('me/spaces/agents/prefs/tabs%3As1', undefined, {
      expectedStatuses: [404],
    });
    expect(client.getQueryData(itemKey)).toEqual({ exists: false });
  });

  it('an absent item (404) resolves and is marked absent (P01)', async () => {
    del.mockRejectedValue(apiError(404));
    const { result } = renderHook(() => useDeleteSpacePreference('agents'), { wrapper });
    await expect(result.current('tabs:s1')).resolves.toBeUndefined();
    expect(client.getQueryData(itemKey)).toEqual({ exists: false });
  });

  it('another failure rejects and changes nothing', async () => {
    del.mockRejectedValue(apiError(500));
    const { result } = renderHook(() => useDeleteSpacePreference('agents'), { wrapper });
    await expect(result.current('tabs:s1')).rejects.toBeInstanceOf(ApiError);
    expect(client.getQueryData(itemKey)).toBeUndefined();
  });

  it('refreshes the Space lists after a delete (P02)', async () => {
    del.mockResolvedValue(undefined);
    const spy = vi.spyOn(client, 'invalidateQueries');
    const { result } = renderHook(() => useDeleteSpacePreference('agents'), { wrapper });
    await act(() => result.current('tabs:s1'));
    expect(spy).toHaveBeenCalledWith({ queryKey: ['space-preferences', 'list', 'agents'] });
  });
});
