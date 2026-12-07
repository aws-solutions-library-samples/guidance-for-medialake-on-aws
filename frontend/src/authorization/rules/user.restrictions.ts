/**
 * User Restriction Rules
 *
 * Defines self-service grants and self-protection restrictions for User
 * resources. Tenant-wide and elevated grants come from permission sets;
 * this module adds the baseline "manage your own profile" capability plus
 * the self-protection invariants that must hold regardless of scopes.
 */

import type { AbilityBuilder } from '@casl/ability';
import { Actions, Subjects } from '../constants';
import type { MediaLakeUser, AppAbility } from '../types';

/**
 * Defines user self-service grants and self-protection restrictions.
 *
 * - Every authenticated user may read and update their own profile.
 * - No user may escalate their own roles, or delete/suspend their own account,
 *   even if their permission set grants `manage` on User.
 *
 * @param builder - The ability builder to define rules on
 * @param user - The user to define rules for
 */
export function defineUserRestrictions(
  builder: AbilityBuilder<AppAbility>,
  user: MediaLakeUser
): void {
  const { can, cannot } = builder;
  const { tenantId, userId } = user;

  // Self-service: users can read and update their own profile.
  can(Actions.READ, Subjects.USER, { tenantId, userId });
  can(Actions.UPDATE, Subjects.USER, { tenantId, userId });

  // ...but cannot escalate their own roles (privilege-escalation guard).
  cannot(Actions.UPDATE, Subjects.USER, ['roles'], { tenantId, userId });

  // Users cannot delete their own account.
  cannot(Actions.DELETE, Subjects.USER, { tenantId, userId });

  // Users cannot suspend their own account.
  cannot(Actions.SUSPEND, Subjects.USER, { tenantId, userId });
}
