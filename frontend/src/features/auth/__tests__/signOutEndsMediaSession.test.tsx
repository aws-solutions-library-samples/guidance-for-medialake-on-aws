/**
 * Sign-out ends the media session BEFORE the provider signs out, while the caller
 * still has the tokens the DELETE /media/access-session call needs. The cookies are
 * HttpOnly and live 12 hours, so leaving them would let the next person on this
 * browser read the tenant's /media/*.
 */
import { describe, it, expect, vi } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import type { ReactNode } from 'react';

const order: string[] = [];
vi.mock('@/shared/api/mediaSession', () => ({
  endMediaSession: vi.fn(async () => {
    order.push('endMediaSession');
  }),
  clearStoredMediaSession: vi.fn(),
}));

import { AuthProvider, useAuth } from '../context/AuthContext';
import type { IAuthProvider } from '../providers/IAuthProvider';

function provider(): IAuthProvider {
  return {
    initialize: async () => {},
    destroy: async () => {},
    restoreSession: async () => null,
    signIn: async () => ({ user: undefined, tokens: undefined }),
    signOut: async () => {
      order.push('provider.signOut');
    },
    getOAuthSignInUrl: async () => 'https://example.com/oauth',
    handleOAuthCallback: async () => {
      throw new Error('Not implemented');
    },
    refreshTokens: async () => {
      throw new Error('Not implemented');
    },
    getAccessToken: async () => 'mock-token',
    respondToChallenge: async () => {
      throw new Error('Not implemented');
    },
  };
}

describe('signOut', () => {
  it('ends the media session first, then signs out of the provider', async () => {
    const p = provider();
    const wrapper = ({ children }: { children: ReactNode }) => (
      <AuthProvider provider={p}>{children}</AuthProvider>
    );
    const { result } = renderHook(() => useAuth(), { wrapper });

    await act(async () => {
      await result.current.signOut();
    });

    expect(order).toEqual(['endMediaSession', 'provider.signOut']);
  });
});
