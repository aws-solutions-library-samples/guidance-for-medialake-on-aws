/**
 * AuthUser → MediaLakeUser Mapper
 *
 * Bridges the structural gap between the auth store's AuthUser type
 * and CASL's MediaLakeUser type. Follows fail-closed philosophy:
 * null/invalid input always returns null.
 *
 * Authorization is now driven by `scopes` (permission strings from JWT)
 * and `teams` (Cognito groups). The `roles` and `groups` fields are
 * kept as empty arrays for backward compatibility.
 */

import type { AuthUser } from '@/features/auth/types';
import type { MediaLakeUser } from '../types';
import { logger } from '@/utils/logger';

/**
 * Maps an AuthUser from the auth store into a MediaLakeUser for CASL.
 *
 * - Returns null for null/invalid input (fail-closed)
 * - Uses only the normalized AuthUser tenant and fails closed when it is absent
 * - Extracts scopes from customClaims as comma-separated string
 * - Maps Cognito groups to teams
 * - Sets roles and groups to empty arrays (deprecated)
 * - Produces no side effects on the input AuthUser object
 */
export function mapAuthUserToMediaLakeUser(authUser: AuthUser | null): MediaLakeUser | null {
  if (!authUser) return null;

  if (!authUser.id || !authUser.email) {
    logger.error('[Authorization] AuthUser missing required fields');
    return null;
  }

  const tenantId = authUser.tenantId.trim();
  if (!tenantId) {
    logger.error('[Authorization] AuthUser missing tenant identity');
    return null;
  }

  const permissions = authUser.customClaims?.['custom:permissions'];
  const scopes =
    typeof permissions === 'string' && permissions.length > 0
      ? permissions
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean)
      : [];

  const teams = authUser.teams ?? [];

  return {
    userId: authUser.id,
    tenantId,
    email: authUser.email,
    scopes,
    teams,
    roles: [],
  };
}
