/**
 * Route Permission Utility
 *
 * Non-hook permission check for TanStack Router `beforeLoad`.
 * Runs outside the React component tree using the non-hook Zustand API.
 *
 * - No-op when user is not authenticated (layout-level auth guard handles redirect)
 * - Throws redirect to '/' when permission is denied
 */

import { redirect } from '@tanstack/react-router';
import { getAuthSession } from '@/features/auth/store/authStore';
import { mapAuthUserToMediaLakeUser } from '../mappers/mapAuthUser';
import { createAbilityFor } from '../ability';
import type { Action, Subject } from '../constants';

/**
 * Checks if the current user has permission to access a route.
 *
 * @param action - The action required for the route
 * @param subject - The subject the action applies to
 * @throws redirect to '/' if the user is authenticated but lacks permission
 */
export function checkRoutePermission(action: Action, subject: Subject): void {
  const session = getAuthSession();

  // Skip if not authenticated — the layout beforeLoad handles auth redirect
  if (session.status !== 'AUTHENTICATED' || !session.user) return;

  const mediaLakeUser = mapAuthUserToMediaLakeUser(session.user);
  const ability = createAbilityFor(mediaLakeUser);

  if (!ability.can(action, subject)) {
    throw redirect({ to: '/' });
  }
}
