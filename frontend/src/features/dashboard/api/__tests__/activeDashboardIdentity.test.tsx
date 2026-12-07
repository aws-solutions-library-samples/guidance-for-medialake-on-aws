import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ActiveDashboard } from '../types';
import { dashboardQueryKeys } from '../keys';

let authUser = { id: 'user-1', tenantId: 'tenant-1' };
const apiGet = vi.hoisted(() => vi.fn(() => new Promise<never>(() => undefined)));

vi.mock('@/features/auth', () => ({ useAuthUser: () => authUser }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: apiGet } };
});

import { useActiveDashboard } from '../hooks';

const oldDashboard = {
  dashboardId: 'old-dashboard',
  name: 'Old tenant dashboard',
  widgets: [],
  layouts: { lg: [], md: [], sm: [] },
  source: 'user',
  enforcement: { allowUserCustomization: true },
  governingUpdate: null,
  isDefault: true,
  version: 1,
  tenantId: 'tenant-1',
  createdAt: '',
  updatedAt: '',
} as ActiveDashboard;

function wrapper(client: QueryClient) {
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

describe('active dashboard identity handoff', () => {
  beforeEach(() => {
    apiGet.mockClear();
    authUser = { id: 'user-1', tenantId: 'tenant-1' };
    localStorage.clear();
  });

  it('never renders the prior tenant cache and removes it after handoff', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const oldKey = dashboardQueryKeys.active('user-1', 'tenant-1');
    client.setQueryData(oldKey, oldDashboard);

    const { result, rerender } = renderHook(() => useActiveDashboard(), {
      wrapper: wrapper(client),
    });
    expect(result.current.data?.dashboardId).toBe('old-dashboard');

    authUser = { id: 'user-1', tenantId: 'tenant-2' };
    rerender();

    expect(result.current.data?.dashboardId).not.toBe('old-dashboard');
    await waitFor(() => expect(client.getQueryData(oldKey)).toBeUndefined());
    expect(client.getQueryState(dashboardQueryKeys.active('user-1', 'tenant-2'))).toBeDefined();
  });
});
