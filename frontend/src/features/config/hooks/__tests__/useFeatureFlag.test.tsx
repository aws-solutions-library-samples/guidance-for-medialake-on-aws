/**
 * useFeatureFlag — the first flag-reading hook in the app.
 *
 * The behaviour that matters is `isResolved`. A bare boolean reads `false` while
 * the tenant detail is in flight, which makes a flag-gated route render the OFF
 * branch and then swap — a visible flash of the wrong screen on every page open.
 * These tests pin that the hook reports "not yet trustworthy" instead.
 */

import { renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseTenantContext = vi.fn();
const mockUseTenant = vi.fn();

vi.mock('@/features/tenants/hooks/useTenantContext', () => ({
  useTenantContext: () => mockUseTenantContext(),
}));

vi.mock('@/features/tenants/api/tenantHooks', () => ({
  useTenant: (id: string, options?: { enabled?: boolean }) => mockUseTenant(id, options),
}));

import { useFeatureFlag } from '../useFeatureFlag';

/** A settled tenant detail carrying the given flag value. */
function resolvedTenant(apiKeys: boolean) {
  return {
    data: {
      tenantId: 't-1',
      name: 'Acme',
      featureFlags: {
        semanticSearch: true,
        workflowCanvas: true,
        apiKeys,
        onboardingEnabled: true,
      },
    },
    isSuccess: true,
    isError: false,
  };
}

/** The tenant detail still in flight — the flash window. */
const pendingTenant = { data: undefined, isSuccess: false, isError: false };

beforeEach(() => {
  vi.clearAllMocks();
  mockUseTenantContext.mockReturnValue({ currentTenantId: 't-1' });
});

describe('useFeatureFlag', () => {
  it('reads the flag from the tenant DETAIL payload', () => {
    mockUseTenant.mockReturnValue(resolvedTenant(true));
    const { result } = renderHook(() => useFeatureFlag('apiKeys'));
    expect(result.current).toEqual({ enabled: true, isResolved: true });
    expect(mockUseTenant).toHaveBeenCalledWith('t-1', undefined);
  });

  it('reports the flag off when the tenant has it off', () => {
    mockUseTenant.mockReturnValue(resolvedTenant(false));
    const { result } = renderHook(() => useFeatureFlag('apiKeys'));
    expect(result.current).toEqual({ enabled: false, isResolved: true });
  });

  /** THE no-flash pin: pending is not "off", it is "not known yet". */
  it('is NOT resolved while the tenant detail is in flight (no legacy-screen flash)', () => {
    mockUseTenant.mockReturnValue(pendingTenant);
    const { result } = renderHook(() => useFeatureFlag('apiKeys'));
    expect(result.current.isResolved).toBe(false);
    expect(result.current.enabled).toBe(false);
  });

  it('resolves once the pending detail settles, flipping enabled in one step', () => {
    mockUseTenant.mockReturnValue(pendingTenant);
    const { result, rerender } = renderHook(() => useFeatureFlag('apiKeys'));
    expect(result.current).toEqual({ enabled: false, isResolved: false });

    mockUseTenant.mockReturnValue(resolvedTenant(true));
    rerender();
    expect(result.current).toEqual({ enabled: true, isResolved: true });
  });

  /**
   * `GET /tenants/{id}` requires `tenants:read`, so an ordinary entity reader
   * gets a 403. That IS a resolved state: the flag is off (fail-safe — the
   * retained legacy screen is the proven floor) and the page must render, not
   * hang on a query that will never succeed.
   */
  it('treats an errored tenant read as resolved-and-off, never as pending', () => {
    mockUseTenant.mockReturnValue({ data: undefined, isSuccess: false, isError: true });
    const { result } = renderHook(() => useFeatureFlag('apiKeys'));
    expect(result.current).toEqual({ enabled: false, isResolved: true });
  });

  /**
   * A disabled query stays `pending` forever in React Query v5, so deriving
   * resolution from `!isPending` would hang the page when there is no tenant.
   */
  it('resolves immediately with no active tenant instead of blocking forever', () => {
    mockUseTenantContext.mockReturnValue({ currentTenantId: null });
    mockUseTenant.mockReturnValue(pendingTenant);
    const { result } = renderHook(() => useFeatureFlag('apiKeys'));
    expect(result.current).toEqual({ enabled: false, isResolved: true });
    expect(mockUseTenant).toHaveBeenCalledWith('', undefined);
  });

  it('defaults an absent flag key to off rather than undefined', () => {
    mockUseTenant.mockReturnValue({
      data: { tenantId: 't-1', name: 'Acme' },
      isSuccess: true,
      isError: false,
    });
    const { result } = renderHook(() => useFeatureFlag('apiKeys'));
    expect(result.current).toEqual({ enabled: false, isResolved: true });
  });
});
