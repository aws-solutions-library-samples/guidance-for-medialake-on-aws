import type { QueryClient } from '@tanstack/react-query';
import { clearStoredMediaSession } from '@/shared/api/mediaSession';
import { queryClient as appQueryClient } from '@/lib/queryClient';
import { logger } from '@/utils/logger';
import type { IAuthProvider } from './providers/IAuthProvider';
import { getAuthActions, getAuthSession, getAuthSessionGeneration } from './store/authStore';
import { forgetApiToken } from '@/shared/player/apiAuthentication';

export interface AuthSessionOwner {
  authProvider: IAuthProvider;
  sessionGeneration: number;
}

export interface AuthSessionFailureOptions {
  owner: AuthSessionOwner;
  queryClient?: QueryClient;
  onAuthFailure?: () => void;
}

let claimedCleanup: Promise<void> | null = null;

export function captureAuthenticatedSessionOwner(
  authProvider: IAuthProvider
): AuthSessionOwner | null {
  if (getAuthSession().status !== 'AUTHENTICATED') return null;
  return { authProvider, sessionGeneration: getAuthSessionGeneration() };
}

export function isAuthSessionOwnerCurrent(owner: AuthSessionOwner | null): boolean {
  return (
    owner !== null &&
    getAuthSession().status === 'AUTHENTICATED' &&
    getAuthSessionGeneration() === owner.sessionGeneration
  );
}

/** Wait for any already-claimed provider sign-out before starting a password sign-in. */
export async function waitForClaimedSessionFailureCleanup(): Promise<void> {
  await claimedCleanup;
}

/**
 * Fail closed exactly once for the captured authenticated provider/session.
 * A stale refresh must never reset a replacement session established while it
 * was in flight.
 */
export async function handleAuthenticatedSessionFailure({
  owner,
  queryClient = appQueryClient,
  onAuthFailure,
}: AuthSessionFailureOptions): Promise<boolean> {
  if (!isAuthSessionOwnerCurrent(owner)) return false;

  getAuthActions().reset();
  forgetApiToken();
  // The tokens are no longer valid, so the cookies cannot be expired from here;
  // forget them so the next sign-in mints its own.
  clearStoredMediaSession();

  const cleanup = (async () => {
    const cancelQueries = queryClient.cancelQueries().catch((error) => {
      logger.error('[Auth] Failed to cancel queries after auth failure', { error });
    });
    queryClient.clear();

    try {
      onAuthFailure?.();
    } catch (error) {
      logger.error('[Auth] Auth-failure callback failed', { error });
    }

    await Promise.all([
      cancelQueries,
      owner.authProvider.signOut().catch((error) => {
        logger.error('[Auth] Provider sign-out after auth failure failed', { error });
      }),
    ]);
  })();

  claimedCleanup = cleanup;
  try {
    await cleanup;
  } finally {
    if (claimedCleanup === cleanup) claimedCleanup = null;
  }

  return true;
}
