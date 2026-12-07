/**
 * Hosted UI Sign-In Redirect Property Tests
 *
 * Covers the `/login` primary action wired through the auth context:
 * `signInWithOAuth('COGNITO')` asks the provider for the Cognito Hosted UI
 * authorize URL and redirects the browser there. This is the ONLY sign-in
 * path (Cognito sole IdP) and the fail-closed entry point for unauthenticated
 * users (unauthenticated users are routed to `/login`, whose action lands here).
 *
 * On failure to build the URL, it fails closed: the session records the error
 * and the call rethrows (so the login page can surface it) — the browser is
 * never navigated to an unknown location.
 *
 * Covers the redirect to the Hosted UI, the fail-closed unauthenticated path, and Cognito as
 * the sole IdP (the provider arg is always 'COGNITO').
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import * as fc from 'fast-check';
import { renderHook, act } from '@testing-library/react';
import { AuthProvider, useAuth } from '../../context/AuthContext';
import { getAuthActions, getAuthSession } from '../../store/authStore';
import type { IAuthProvider } from '../../providers/IAuthProvider';
import { createAuthError } from '../../types';

/**
 * Build a mock provider whose getOAuthSignInUrl resolves to `url` or rejects.
 * Records the provider argument it was called with so the test can assert the
 * Cognito-sole-IdP contract (`'COGNITO'`).
 */
function createMockProvider(
  getUrl: (provider: string) => Promise<string>,
  calls: string[]
): IAuthProvider {
  return {
    initialize: async () => {},
    destroy: async () => {},
    restoreSession: async () => null,
    signIn: async () => ({ user: undefined, tokens: undefined }),
    signOut: async () => {},
    getOAuthSignInUrl: async (provider: string) => {
      calls.push(provider);
      return getUrl(provider);
    },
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

function createWrapper(provider: IAuthProvider) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <AuthProvider provider={provider}>{children}</AuthProvider>;
  };
}

describe('Hosted UI Sign-In Redirect (signInWithOAuth via context)', () => {
  // Capture window.location.href assignments without triggering jsdom navigation.
  let hrefSpy: ReturnType<typeof vi.fn<(value: string) => void>>;
  let originalLocation: Location;

  beforeEach(() => {
    getAuthActions().reset();
    originalLocation = window.location;
    hrefSpy = vi.fn();
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: {
        ...originalLocation,
        get href() {
          return originalLocation.href;
        },
        set href(value: string) {
          hrefSpy(value);
        },
      },
    });
  });

  afterEach(() => {
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: originalLocation,
    });
  });

  it("redirects the browser to the provider's Hosted UI URL using identity_provider COGNITO", async () => {
    await fc.assert(
      fc.asyncProperty(
        fc.webUrl().map((base) => `${base}/oauth2/authorize?identity_provider=COGNITO`),
        async (oauthUrl) => {
          hrefSpy.mockClear();
          const calls: string[] = [];
          const provider = createMockProvider(async () => oauthUrl, calls);
          const wrapper = createWrapper(provider);
          const { result } = renderHook(() => useAuth(), { wrapper });

          await act(async () => {
            await new Promise((r) => setTimeout(r, 10));
          });

          await act(async () => {
            await result.current.signInWithOAuth('COGNITO');
          });

          // The browser was redirected to exactly the URL the provider built.
          expect(hrefSpy).toHaveBeenCalledWith(oauthUrl);
          // Cognito sole IdP: the provider is always asked for 'COGNITO'.
          expect(calls).toEqual(['COGNITO']);

          act(() => {
            getAuthActions().reset();
          });
        }
      ),
      { numRuns: 100 }
    );
  });

  it('fails closed when the Hosted UI URL cannot be built: error recorded, rethrows, no redirect', async () => {
    const calls: string[] = [];
    const provider = createMockProvider(async () => {
      throw createAuthError('UNKNOWN_ERROR', 'OAuth is not configured');
    }, calls);
    const wrapper = createWrapper(provider);
    const { result } = renderHook(() => useAuth(), { wrapper });

    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });

    let threw = false;
    await act(async () => {
      try {
        await result.current.signInWithOAuth('COGNITO');
      } catch {
        threw = true;
      }
    });

    // Fail closed: rethrows, records the error, and never navigates the browser.
    expect(threw).toBe(true);
    expect(hrefSpy).not.toHaveBeenCalled();
    const session = getAuthSession();
    expect(session.status).not.toBe('AUTHENTICATED');
    expect(session.error?.code).toBe('UNKNOWN_ERROR');
  });
});
