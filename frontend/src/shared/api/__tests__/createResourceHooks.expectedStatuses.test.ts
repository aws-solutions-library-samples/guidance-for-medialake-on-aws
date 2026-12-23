/**
 * A resource read may name statuses that are expected for that one read (`expectedStatuses`).
 * The hook hands them to the API client, which then skips its global error report for them.
 * A read that names none is reported as before.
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

import { createResourceHooks } from '../createResourceHooks';
import { createQueryKeys } from '../queryKeys';

type Row = { id: string; tenantId: string; createdAt: string; updatedAt: string };
const hooks = createResourceHooks<Row, Partial<Row>, Partial<Row>, Record<string, never>>({
  name: 'Thing',
  basePath: 'things',
  keys: createQueryKeys<Record<string, never>>('things'),
  keyField: 'id',
});

const wrapper = ({ children }: { children: ReactNode }) =>
  createElement(
    QueryClientProvider,
    { client: new QueryClient({ defaultOptions: { queries: { retry: false } } }) },
    children
  );

beforeEach(() => {
  get.mockReset();
  get.mockResolvedValue({ data: { id: 'a', items: [] } });
});

describe('expectedStatuses on a resource read', () => {
  it('is passed to the client on a detail read', async () => {
    renderHook(() => hooks.useDetail('a', { expectedStatuses: [403] }), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(get.mock.calls[0][0]).toBe('things/a');
    expect(get.mock.calls[0][1]).toMatchObject({ expectedStatuses: [403] });
  });

  it('is passed to the client on a list read', async () => {
    renderHook(() => hooks.useList(undefined, { expectedStatuses: [403] }), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(get.mock.calls[0][1]).toMatchObject({ expectedStatuses: [403] });
  });

  it('is absent when the read names none', async () => {
    renderHook(() => hooks.useDetail('a'), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(get.mock.calls[0][1].expectedStatuses).toBeUndefined();
  });
});
