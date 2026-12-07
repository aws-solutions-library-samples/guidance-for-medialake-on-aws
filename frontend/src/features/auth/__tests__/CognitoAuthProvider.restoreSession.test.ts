/**
 * A new tab restores the session from the tokens Amplify returns. Their own
 * expiry decides whether to refresh; the new tab's empty TokenManager must not.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

const fetchAuthSession = vi.hoisted(() => vi.fn());
vi.mock('aws-amplify', () => ({ Amplify: { configure: vi.fn() } }));
vi.mock('aws-amplify/auth', () => ({
  fetchAuthSession,
  getCurrentUser: vi.fn().mockResolvedValue({ userId: 'user-1' }),
  signIn: vi.fn(),
  signOut: vi.fn(),
  confirmSignIn: vi.fn(),
}));

import { CognitoAuthProvider } from '../providers/CognitoAuthProvider';

function jwt(payload: Record<string, unknown>): string {
  return [
    btoa(JSON.stringify({ alg: 'none', typ: 'JWT' })),
    btoa(JSON.stringify(payload)),
    btoa('signature'),
  ].join('.');
}

function session(expOffsetSeconds: number) {
  const exp = Math.floor(Date.now() / 1000) + expOffsetSeconds;
  const access = { sub: 'user-1', exp };
  const id = { sub: 'user-1', email: 'user@example.com', exp };
  return {
    tokens: {
      accessToken: { payload: access, toString: () => jwt(access) },
      idToken: { payload: id, toString: () => jwt(id) },
    },
  };
}

function provider() {
  return new CognitoAuthProvider({
    region: 'us-east-1',
    userPoolId: 'us-east-1_test',
    userPoolClientId: 'client',
    identityPoolId: 'us-east-1:identity',
    tokenStorage: 'memory',
  });
}

const forcedRefreshes = () =>
  fetchAuthSession.mock.calls.filter(([options]) => options?.forceRefresh === true).length;

beforeEach(() => fetchAuthSession.mockReset());

describe('CognitoAuthProvider.restoreSession', () => {
  it('keeps fresh restored tokens without a forced refresh', async () => {
    fetchAuthSession.mockResolvedValue(session(3000));

    const result = await provider().restoreSession();

    expect(result?.user.id).toBe('user-1');
    expect(fetchAuthSession).toHaveBeenNthCalledWith(1, { forceRefresh: false });
    expect(forcedRefreshes()).toBe(0);
  });

  it('still forces a refresh when the restored tokens have expired', async () => {
    fetchAuthSession.mockResolvedValueOnce(session(-10)).mockResolvedValue(session(3000));

    const result = await provider().restoreSession();

    expect(result?.tokens.expiresIn).toBeGreaterThan(0);
    expect(forcedRefreshes()).toBe(1);
  });
});
