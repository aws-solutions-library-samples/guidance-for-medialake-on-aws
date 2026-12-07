/**
 * AuthStateWatcher Component
 *
 * Watches for authentication state changes and redirects to login
 * when the session transitions from AUTHENTICATED to UNAUTHENTICATED.
 */

import { useEffect, useRef } from 'react';
import { useNavigate, useLocation } from '@tanstack/react-router';
import { useAuthSession } from '../store/authStore';
import type { AuthSessionStatus } from '../types';

/**
 * AuthStateWatcher Component
 *
 * Monitors auth session status and redirects to login when session expires.
 * Should be placed inside the router context but outside protected routes.
 */
export function AuthStateWatcher() {
  const navigate = useNavigate();
  const location = useLocation();
  const session = useAuthSession();
  const previousStatusRef = useRef<AuthSessionStatus>(session.status);

  useEffect(() => {
    const previousStatus = previousStatusRef.current;
    const currentStatus = session.status;

    // Update ref for next comparison
    previousStatusRef.current = currentStatus;

    // Check if session transitioned to UNAUTHENTICATED from a state
    // where the user was (or might have been) authenticated:
    // - AUTHENTICATED → UNAUTHENTICATED: session expired
    // - LOADING → UNAUTHENTICATED: session restoration failed on page load
    if (
      (previousStatus === 'AUTHENTICATED' || previousStatus === 'LOADING') &&
      currentStatus === 'UNAUTHENTICATED'
    ) {
      // Don't redirect if the case-insensitive router already resolved login.
      if (location.pathname.replace(/\/+$/, '').toLowerCase() === '/login') {
        return;
      }

      // Preserve the router's complete destination for redirect after re-login.
      void navigate({
        to: '/login',
        search: { redirect: location.href },
        replace: true,
      });
    }
  }, [session.status, navigate, location.href, location.pathname]);

  // This component doesn't render anything
  return null;
}
