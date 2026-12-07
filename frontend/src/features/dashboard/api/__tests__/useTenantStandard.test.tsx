import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const apiGet = vi.hoisted(() => vi.fn());

vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ id: 'u', tenantId: 't' }) }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: apiGet } };
});

import { useTenantStandard } from '../hooks';

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe('useTenantStandard', () => {
  it('reads a tenant with no standard as null, from a successful answer', async () => {
    apiGet.mockResolvedValueOnce({ data: null });
    const { result } = renderHook(() => useTenantStandard(), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toBeNull();
    expect(apiGet).toHaveBeenCalledWith('dashboards/tenant-standard');
  });

  it('returns the standard when the tenant has one', async () => {
    apiGet.mockResolvedValueOnce({ data: { version: 2, widgets: [] } });
    const { result } = renderHook(() => useTenantStandard(), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual({ version: 2, widgets: [] });
  });
});
