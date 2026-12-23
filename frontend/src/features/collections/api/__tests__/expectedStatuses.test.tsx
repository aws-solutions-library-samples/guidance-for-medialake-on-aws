/**
 * The Collections reads that name an expected 403 pass it to the API client, so a viewer or an
 * editor without the right does not log an app error on a hard load. A read that names none is
 * reported as before. Real hooks; only the network is stubbed.
 */
import { createElement, type ReactNode } from 'react';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api/apiClient', () => ({
  api: { get, post: vi.fn(), patch: vi.fn(), put: vi.fn(), delete: vi.fn() },
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { useCollectionAncestors, useCollection } from '../collections';
import { useCollectionType, useCollectionTypes } from '../collectionTypes';

const wrapper = ({ children }: { children: ReactNode }) =>
  createElement(
    QueryClientProvider,
    { client: new QueryClient({ defaultOptions: { queries: { retry: false } } }) },
    children
  );

const lastOptions = () =>
  get.mock.calls[get.mock.calls.length - 1]?.[1] as { expectedStatuses?: number[] };

beforeEach(() => {
  get.mockReset();
  get.mockResolvedValue({ data: { id: 'c1', items: [], schema: null } });
});

describe('collection reads and an expected 403', () => {
  it('the ancestors read passes it when asked, and names nothing by default', async () => {
    renderHook(() => useCollectionAncestors('c1', [403]), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    expect(get.mock.calls[0][0]).toBe('collections/c1/ancestors');
    expect(lastOptions().expectedStatuses).toEqual([403]);
    renderHook(() => useCollectionAncestors('c2'), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    expect(lastOptions().expectedStatuses).toBeUndefined();
  });

  it('the collection, type and type list reads pass it when asked', async () => {
    renderHook(() => useCollection('c1', [403]), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
    expect(get.mock.calls[0][0]).toBe('collections/c1');
    expect(lastOptions().expectedStatuses).toEqual([403]);
    renderHook(() => useCollectionType('default', { expectedStatuses: [403] }), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    expect(lastOptions().expectedStatuses).toEqual([403]);
    renderHook(() => useCollectionTypes(undefined, { expectedStatuses: [403] }), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalledTimes(3));
    expect(lastOptions().expectedStatuses).toEqual([403]);
  });
});
