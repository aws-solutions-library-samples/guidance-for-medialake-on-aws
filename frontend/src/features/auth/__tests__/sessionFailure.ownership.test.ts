import { QueryClient } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const forgetApiToken = vi.hoisted(() => vi.fn());
vi.mock('@/shared/player/apiAuthentication', () => ({ forgetApiToken }));
import type { IAuthProvider } from '../providers/IAuthProvider';
import { getAuthActions, getAuthSession } from '../store/authStore';
import type { AuthTokens, AuthUser } from '../types';
import {
  captureAuthenticatedSessionOwner,
  handleAuthenticatedSessionFailure,
  waitForClaimedSessionFailureCleanup,
} from '../sessionFailure';

const tokens: AuthTokens = {
  accessToken: 'token',
  expiresIn: 3600,
  tokenType: 'Bearer',
  issuedAt: 1,
};

function user(id: string): AuthUser {
  return {
    id,
    email: `${id}@example.com`,
    tenantId: 'tenant-1',
    teams: [],
    roles: [],
    customClaims: {},
  };
}

function provider(signOut = vi.fn().mockResolvedValue(undefined)): IAuthProvider {
  return { signOut } as unknown as IAuthProvider;
}

describe('authenticated session failure ownership', () => {
  beforeEach(() => {
    getAuthActions().reset();
    forgetApiToken.mockClear();
  });

  it("drops the media player's cached token with the session", async () => {
    getAuthActions().setAuthenticated(user('u-1'), tokens);
    const owner = captureAuthenticatedSessionOwner(provider())!;
    await handleAuthenticatedSessionFailure({ owner, queryClient: new QueryClient() });
    expect(forgetApiToken).toHaveBeenCalledTimes(1);
  });

  it('ignores a stale failure after a replacement session is established', async () => {
    const staleProvider = provider();
    getAuthActions().setAuthenticated(user('old-user'), tokens);
    const owner = captureAuthenticatedSessionOwner(staleProvider)!;

    getAuthActions().setAuthenticated(user('replacement-user'), { ...tokens, accessToken: 'new' });

    await expect(
      handleAuthenticatedSessionFailure({ owner, queryClient: new QueryClient() })
    ).resolves.toBe(false);
    expect(getAuthSession().user?.id).toBe('replacement-user');
    expect(staleProvider.signOut).not.toHaveBeenCalled();
  });

  it('exposes the claimed cleanup so a new password sign-in can wait for global sign-out', async () => {
    let finishSignOut!: () => void;
    const signOut = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          finishSignOut = resolve;
        })
    );
    const authProvider = provider(signOut);
    getAuthActions().setAuthenticated(user('old-user'), tokens);
    const owner = captureAuthenticatedSessionOwner(authProvider)!;

    const cleanup = handleAuthenticatedSessionFailure({ owner, queryClient: new QueryClient() });
    let waited = false;
    const waiter = waitForClaimedSessionFailureCleanup().then(() => {
      waited = true;
    });
    await Promise.resolve();
    expect(waited).toBe(false);

    finishSignOut();
    await Promise.all([cleanup, waiter]);
    expect(waited).toBe(true);
  });
});
