import type { ReactNode } from 'react';
import { QueryClient } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider, useAuth } from '../context/AuthContext';
import { getAuthActions, getAuthSession } from '../store/authStore';
import type { IAuthProvider } from '../providers/IAuthProvider';
import type { AuthTokens, AuthUser, RefreshResult } from '../types';

const user: AuthUser = {
  id: 'user-1',
  email: 'user@example.com',
  tenantId: 'tenant-1',
  teams: [],
  roles: [],
  customClaims: {},
};
const tokens: AuthTokens = {
  accessToken: 'access-token',
  idToken: 'id-token',
  expiresIn: 3600,
  tokenType: 'Bearer',
  issuedAt: 1,
};

function providerWithFailedRefresh(): IAuthProvider {
  return {
    initialize: vi.fn().mockResolvedValue(undefined),
    destroy: vi.fn().mockResolvedValue(undefined),
    restoreSession: vi.fn().mockResolvedValue({ user, tokens }),
    signIn: vi.fn(),
    signOut: vi.fn().mockRejectedValue(new Error('global sign-out failed')),
    getOAuthSignInUrl: vi.fn(),
    handleOAuthCallback: vi.fn(),
    refreshTokens: vi.fn().mockRejectedValue(new Error('refresh failed')),
    getAccessToken: vi.fn(),
    respondToChallenge: vi.fn(),
  } as IAuthProvider;
}

describe('AuthContext refresh failure', () => {
  beforeEach(() => {
    getAuthActions().reset();
  });

  it('resets auth and query state once even when failures are concurrent and sign-out rejects', async () => {
    const provider = providerWithFailedRefresh();
    const queryClient = new QueryClient();
    queryClient.setQueryData(['private'], { secret: true });
    const clearSpy = vi.spyOn(queryClient, 'clear');
    const wrapper = ({ children }: { children: ReactNode }) => (
      <AuthProvider provider={provider} queryClient={queryClient}>
        {children}
      </AuthProvider>
    );
    const { result } = renderHook(() => useAuth(), { wrapper });

    await waitFor(() => expect(result.current.isAuthenticated).toBe(true));

    await act(async () => {
      await Promise.allSettled([
        result.current.forceTokenRefreshAndUpdate(),
        result.current.forceTokenRefreshAndUpdate(),
      ]);
    });

    expect(getAuthSession().status).toBe('UNAUTHENTICATED');
    expect(queryClient.getQueryCache().getAll()).toHaveLength(0);
    expect(clearSpy).toHaveBeenCalledOnce();
    expect(provider.signOut).toHaveBeenCalledOnce();
  });
});

describe('AuthContext refresh ownership', () => {
  beforeEach(() => {
    getAuthActions().reset();
  });

  it('ignores stale refresh success after a replacement session', async () => {
    let resolveRefresh!: (value: { user: AuthUser; tokens: AuthTokens }) => void;
    const provider = providerWithFailedRefresh();
    provider.refreshTokens = vi.fn(
      () =>
        new Promise<RefreshResult>((resolve) => {
          resolveRefresh = resolve;
        })
    );
    provider.signOut = vi.fn().mockResolvedValue(undefined);
    const wrapper = ({ children }: { children: ReactNode }) => (
      <AuthProvider provider={provider}>{children}</AuthProvider>
    );
    const { result } = renderHook(() => useAuth(), { wrapper });
    await waitFor(() => expect(result.current.isAuthenticated).toBe(true));

    const pending = result.current.forceTokenRefreshAndUpdate();
    const replacement = { ...user, id: 'user-2', email: 'replacement@example.com' };
    act(() => {
      getAuthActions().setAuthenticated(replacement, { ...tokens, accessToken: 'replacement' });
    });
    resolveRefresh({ user: { ...user, tenantId: 'stale-tenant' }, tokens });
    await pending;

    expect(getAuthSession().user).toEqual(replacement);
    expect(getAuthSession().tokens?.accessToken).toBe('replacement');
  });
});
