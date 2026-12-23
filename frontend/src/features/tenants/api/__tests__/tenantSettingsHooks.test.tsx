/**
 * Tenant settings hooks.
 *
 * - `useUpdateTenantSettings` writes to `PATCH tenants/{id}/settings`.
 * - `useMemberTenantSettings` reads `GET tenants/member-settings` and is keyed by the
 *   active tenant, so a tenant switch refetches.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const mockGet = vi.fn();
const mockPatch = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => mockGet(...args),
      patch: (...args: unknown[]) => mockPatch(...args),
    },
  };
});

let mockActiveTenantId: string | undefined = 't-one';
vi.mock('@/features/config/api/configHooks', () => ({
  useActiveTenant: () => ({
    data: mockActiveTenantId ? { tenantId: mockActiveTenantId } : undefined,
  }),
}));

import { useMemberTenantSettings, useUpdateTenantSettings } from '../tenantHooks';

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return {
    queryClient,
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    ),
  };
}

describe('tenant settings hooks', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockActiveTenantId = 't-one';
  });

  it('patches tenants/{id}/settings', async () => {
    mockPatch.mockResolvedValue({ data: { tenantId: 't-9' } });
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useUpdateTenantSettings('t-9'), { wrapper });

    await result.current.mutateAsync({ apiKeysEnabled: false });

    expect(mockPatch).toHaveBeenCalledWith('tenants/t-9/settings', { apiKeysEnabled: false });
  });

  it('reads tenants/member-settings', async () => {
    mockGet.mockResolvedValue({ data: { tenantId: 't-one', apiKeysEnabled: false } });
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useMemberTenantSettings(), { wrapper });

    await waitFor(() =>
      expect(result.current.data).toEqual({ tenantId: 't-one', apiKeysEnabled: false })
    );
    expect(mockGet).toHaveBeenCalledWith('tenants/member-settings');
  });

  it('refetches when the active tenant changes', async () => {
    mockGet.mockResolvedValue({ data: { tenantId: 'x', apiKeysEnabled: true } });
    const { wrapper } = createWrapper();
    const { rerender } = renderHook(() => useMemberTenantSettings(), { wrapper });
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(1));

    mockActiveTenantId = 't-two';
    rerender();

    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2));
  });

  it('does not call the server before the active tenant is known', async () => {
    mockActiveTenantId = undefined;
    const { wrapper } = createWrapper();
    renderHook(() => useMemberTenantSettings(), { wrapper });

    await new Promise((r) => setTimeout(r, 20));
    expect(mockGet).not.toHaveBeenCalled();
  });
});
