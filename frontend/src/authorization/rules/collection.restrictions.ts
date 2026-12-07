/**
 * Collection Restriction Rules
 *
 * Defines instance-level restrictions for Collection resources.
 * Grant logic is handled by definePermissionSetRules (permission-set-driven).
 *
 * Visibility-based read access and member management are now granted
 * via permission sets using sub-resource subjects (CollectionMember, CollectionItem).
 */

import type { AbilityBuilder } from '@casl/ability';
import { Actions, Subjects, CollectionVisibility } from '../constants';
import type { MediaLakeUser, AppAbility } from '../types';

/**
 * Defines collection restriction rules (cannot-only).
 *
 * These restrictions enforce visibility constraints on collections.
 *
 * @param builder - The ability builder to define rules on
 * @param user - The user to define rules for
 */
export function defineCollectionRestrictions(
  builder: AbilityBuilder<AppAbility>,
  user: MediaLakeUser
): void {
  const { cannot } = builder;
  const { tenantId, userId } = user;

  // Private collections cannot be read by non-owners
  cannot(Actions.READ, Subjects.COLLECTION, {
    tenantId,
    visibility: CollectionVisibility.PRIVATE,
  });

  // Re-allow owners to read their own private collections
  // (this is a grant that overrides the restriction above)
  builder.can(Actions.READ, Subjects.COLLECTION, {
    tenantId,
    ownerId: userId,
  });
}
