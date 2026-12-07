import { QueryClient } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { IAuthProvider } from '@/features/auth';
import { getAuthActions, getAuthSession } from '@/features/auth/store/authStore';
import type { AuthTokens, AuthUser } from '@/features/auth/types';

const initializeApiClient = vi.fn();
vi.mock('@/shared/api', () => ({
  initializeApiClient: (...args: unknown[]) => initializeApiClient(...args),
  createGlobalErrorHandler: vi.fn(() => vi.fn()),
  // Read at module scope by the player's API authentication, which this module imports.
  getApiAccessToken: vi.fn(async () => null),
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { initApiClientWithAuth } from '../initApiClient';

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

function createProvider(): IAuthProvider {
  return {
    initialize: vi.fn(),
    destroy: vi.fn(),
    restoreSession: vi.fn(),
    signIn: vi.fn(),
    signOut: vi.fn().mockRejectedValue(new Error('sign-out rejected')),
    getOAuthSignInUrl: vi.fn(),
    handleOAuthCallback: vi.fn(),
    refreshTokens: vi.fn(),
    getAccessToken: vi.fn(),
    respondToChallenge: vi.fn(),
  } as IAuthProvider;
}

describe('initApiClientWithAuth refresh failure integration', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getAuthActions().reset();
  });

  it('claims one authenticated session before async cleanup', async () => {
    const authProvider = createProvider();
    const queryClient = new QueryClient();
    const onAuthFailure = vi.fn();
    queryClient.setQueryData(['private'], { secret: true });
    getAuthActions().setAuthenticated(user, tokens);

    initApiClientWithAuth({ authProvider, queryClient, onAuthFailure });
    const config = initializeApiClient.mock.calls[0][0] as {
      captureAuthRefreshOwner: () => unknown;
      onAuthFailure: (owner: unknown) => void;
    };
    const owner = config.captureAuthRefreshOwner();

    config.onAuthFailure(owner);
    config.onAuthFailure(owner);

    expect(getAuthSession().status).toBe('UNAUTHENTICATED');
    await vi.waitFor(() => expect(authProvider.signOut).toHaveBeenCalledOnce());
    await vi.waitFor(() => expect(queryClient.getQueryCache().getAll()).toHaveLength(0));
    expect(onAuthFailure).toHaveBeenCalledOnce();
  });
});
