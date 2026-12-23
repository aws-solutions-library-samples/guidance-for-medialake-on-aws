/**
 * Unit tests for useTenantSwitch hook.
 *
 * Verifies the 3-step tenant switch flow:
 * 1. PUT to `me/active-tenant`
 * 2. Force-refresh the Cognito JWT
 * 3. Invalidate all React Query caches
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

// Mocks

const mockPut = vi.fn();
vi.mock('@/shared/api', () => ({
  api: {
    put: (...args: unknown[]) => mockPut(...args),
  },
}));

const mockForceTokenRefreshAndUpdate = vi.fn();
vi.mock('@/features/auth/context/AuthContext', () => ({
  useAuth: () => ({
    forceTokenRefreshAndUpdate: mockForceTokenRefreshAndUpdate,
  }),
}));

const mockClearActiveSession = vi.fn();
vi.mock('@/features/chat/store/chatStore', () => ({
  getChatState: () => ({ actions: { clearActiveSession: mockClearActiveSession } }),
}));

vi.mock('@/utils/logger', () => ({
  logger: {
    info: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
    debug: vi.fn(),
  },
}));

// Helpers

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return {
    queryClient,
    wrapper: ({ children }: { children: ReactNode }) =>
      QueryClientProvider({ client: queryClient, children }),
  };
}

// Import after mocks are set up
import { useTenantSwitch } from '../useTenantSwitch';

// Tests

describe('useTenantSwitch', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockPut.mockResolvedValue({ data: { tenantId: 't-target', name: 'Target Tenant' } });
    mockForceTokenRefreshAndUpdate.mockResolvedValue(undefined);
  });

  it('calls PUT to me/active-tenant with correct tenant ID', async () => {
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useTenantSwitch(), { wrapper });

    await result.current.switchTenant('t-target');

    expect(mockPut).toHaveBeenCalledWith('me/active-tenant', { tenantId: 't-target' });
  });

  it('calls forceTokenRefreshAndUpdate after PUT succeeds', async () => {
    const callOrder: string[] = [];
    mockPut.mockImplementation(async () => {
      callOrder.push('put');
      return { data: { tenantId: 't-target' } };
    });
    mockForceTokenRefreshAndUpdate.mockImplementation(async () => {
      callOrder.push('tokenRefresh');
    });

    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useTenantSwitch(), { wrapper });

    await result.current.switchTenant('t-target');

    expect(callOrder.indexOf('put')).toBeLessThan(callOrder.indexOf('tokenRefresh'));
    expect(mockForceTokenRefreshAndUpdate).toHaveBeenCalledOnce();
  });

  it('resets all queries after token refresh', async () => {
    const { queryClient, wrapper } = createWrapper();
    const invalidateSpy = vi.spyOn(queryClient, 'resetQueries');

    const { result } = renderHook(() => useTenantSwitch(), { wrapper });

    await result.current.switchTenant('t-target');

    expect(invalidateSpy).toHaveBeenCalledOnce();
  });

  it('clears the active chat session once the switch succeeds, after the caches are cleared', async () => {
    const { queryClient, wrapper } = createWrapper();
    const order: string[] = [];
    vi.spyOn(queryClient, 'resetQueries').mockImplementation(async () => void order.push('reset'));
    mockClearActiveSession.mockImplementation(() => order.push('chat'));
    const { result } = renderHook(() => useTenantSwitch(), { wrapper });

    await result.current.switchTenant('t-target');

    expect(mockClearActiveSession).toHaveBeenCalledOnce();
    expect(order).toEqual(['reset', 'chat']);
  });

  it('keeps the active chat session when the switch fails', async () => {
    mockPut.mockRejectedValue(new Error('Network error'));
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useTenantSwitch(), { wrapper });

    await expect(result.current.switchTenant('t-target')).rejects.toThrow();

    expect(mockClearActiveSession).not.toHaveBeenCalled();
  });

  it('returns error state when POST fails', async () => {
    mockPut.mockRejectedValue(new Error('Network error'));

    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useTenantSwitch(), { wrapper });

    await expect(result.current.switchTenant('t-target')).rejects.toThrow('Network error');

    await waitFor(() => {
      expect(result.current.isError).toBe(true);
      expect(result.current.error?.message).toBe('Network error');
    });

    // Token refresh should NOT have been called
    expect(mockForceTokenRefreshAndUpdate).not.toHaveBeenCalled();
  });

  it('returns error state when token refresh fails', async () => {
    mockForceTokenRefreshAndUpdate.mockRejectedValue(new Error('Token refresh failed'));

    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useTenantSwitch(), { wrapper });

    await expect(result.current.switchTenant('t-target')).rejects.toThrow('Token refresh failed');

    await waitFor(() => {
      expect(result.current.isError).toBe(true);
      expect(result.current.error?.message).toBe('Token refresh failed');
    });
  });

  it('isPending is true during switch', async () => {
    let resolvePost: (value: unknown) => void;
    mockPut.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolvePost = resolve;
        })
    );

    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useTenantSwitch(), { wrapper });

    // Start the mutation but don't await it
    const promise = result.current.switchTenant('t-target');

    await waitFor(() => {
      expect(result.current.isPending).toBe(true);
    });

    // Resolve and complete
    resolvePost!({ data: { tenantId: 't-target' } });
    await promise;

    await waitFor(() => {
      expect(result.current.isPending).toBe(false);
    });
  });
});
