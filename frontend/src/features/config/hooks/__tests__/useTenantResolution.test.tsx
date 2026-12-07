import { StrictMode, type ReactNode } from 'react';
import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

let user: { id: string; tenantId: string } | null;
let sessionGeneration: number;
const refetch = vi.fn();
const switchTenant = vi.fn();
let memberships: {
  data: Array<{ tenantId: string }> | undefined;
  isLoading: boolean;
  isError: boolean;
};

vi.mock('@/features/auth/store/authStore', () => ({
  useAuthUser: () => user,
  useAuthSessionGeneration: () => sessionGeneration,
  getAuthSessionGeneration: () => sessionGeneration,
  getAuthSession: () => ({ status: 'AUTHENTICATED', user }),
}));
vi.mock('../../api/configHooks', () => ({
  useMyTenants: () => ({ ...memberships, refetch }),
}));
vi.mock('../useTenantSwitch', () => ({
  useTenantSwitch: () => ({ switchTenant }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), error: vi.fn() },
}));

import { useTenantResolution } from '../useTenantResolution';

const strictWrapper = ({ children }: { children: ReactNode }) => (
  <StrictMode>{children}</StrictMode>
);

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('useTenantResolution', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    user = { id: 'user-1', tenantId: '' };
    sessionGeneration = 1;
    memberships = {
      data: [{ tenantId: 'tenant-1' }],
      isLoading: false,
      isError: false,
    };
    switchTenant.mockImplementation(async (tenantId: string) => {
      user = user ? { ...user, tenantId } : user;
      return { tenantId };
    });
  });

  it('attempts a sole membership once, stops after rejection, and retries only manually', async () => {
    switchTenant.mockRejectedValue(new Error('bind failed'));
    const { result, rerender } = renderHook(() => useTenantResolution(), {
      wrapper: strictWrapper,
    });

    await waitFor(() => expect(result.current.status).toBe('error'));
    rerender();
    expect(switchTenant).toHaveBeenCalledOnce();

    act(() => {
      if (result.current.status === 'error') result.current.retry();
    });
    await waitFor(() => expect(switchTenant).toHaveBeenCalledTimes(2));
  });

  it('surfaces membership fetch failure with a manual refetch', () => {
    memberships = { data: undefined, isLoading: false, isError: true };
    const { result } = renderHook(() => useTenantResolution());

    expect(result.current.status).toBe('error');
    act(() => {
      if (result.current.status === 'error') result.current.retry();
    });
    expect(refetch).toHaveBeenCalledOnce();
    expect(switchTenant).not.toHaveBeenCalled();
  });

  it('surfaces an unusable sole membership instead of loading forever', () => {
    memberships = { data: [{ tenantId: '   ' }], isLoading: false, isError: false };
    const { result } = renderHook(() => useTenantResolution());

    expect(result.current.status).toBe('error');
    expect(switchTenant).not.toHaveBeenCalled();
  });

  it('allows one new automatic attempt for a replacement same-user session', async () => {
    const { rerender } = renderHook(() => useTenantResolution());
    await waitFor(() => expect(switchTenant).toHaveBeenCalledOnce());

    user = { id: 'user-1', tenantId: '' };
    sessionGeneration = 2;
    rerender();
    await waitFor(() => expect(switchTenant).toHaveBeenCalledTimes(2));
  });

  it('ignores stale same-user session completion', async () => {
    const first = deferred<{ tenantId: string }>();
    const second = deferred<{ tenantId: string }>();
    switchTenant.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const { result, rerender } = renderHook(() => useTenantResolution());
    await waitFor(() => expect(switchTenant).toHaveBeenCalledOnce());

    sessionGeneration = 2;
    user = { id: 'user-1', tenantId: '' };
    rerender();
    await waitFor(() => expect(switchTenant).toHaveBeenCalledTimes(2));

    first.reject(new Error('stale failure'));
    await act(async () => {
      await Promise.resolve();
    });
    expect(result.current.status).toBe('auto-binding');
    await act(async () => {
      second.resolve({ tenantId: 'tenant-1' });
      await Promise.resolve();
    });
  });

  it('reports non-convergence when refreshed auth does not contain the requested tenant', async () => {
    switchTenant.mockResolvedValue({ tenantId: 'tenant-1' });
    const { result } = renderHook(() => useTenantResolution());

    await waitFor(() => expect(result.current.status).toBe('error'));
    expect(result.current).toMatchObject({ source: 'auto-bind' });
  });
});
