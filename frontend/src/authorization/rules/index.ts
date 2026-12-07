/**
 * Permission Rules Combiner
 *
 * Combines the permission-set-driven grant source with all restriction modules
 * and applies them to an ability builder.
 */

import type { AbilityBuilder } from '@casl/ability';
import type { AppAbility } from '../types';
import type { MediaLakeUser } from '../types';
import { definePermissionSetRules } from './permissionSet.rules';
import { defineAssetRestrictions } from './asset.restrictions';
import { defineCollectionRestrictions } from './collection.restrictions';
import { defineWorkflowRestrictions } from './workflow.restrictions';
import { defineUserRestrictions } from './user.restrictions';
import { definePipelineRestrictions } from './pipeline.restrictions';

/**
 * Normalizes user object to ensure arrays exist.
 *
 * @param user - The user to normalize
 * @returns Normalized user with guaranteed arrays
 */
function normalizeUser(user: MediaLakeUser): MediaLakeUser {
  return {
    ...user,
    scopes: user.scopes ?? [],
    teams: user.teams ?? [],
  };
}

/**
 * Validates user has required properties for rule definition.
 *
 * @param user - The user to validate
 * @returns True if user is valid for rule definition
 */
function isValidUser(user: MediaLakeUser): boolean {
  return Boolean(user.tenantId && user.userId);
}

/**
 * Defines all permission rules for a user.
 * Called by createAbilityFor to populate the ability.
 *
 * Grant rules come from permission sets (scopes in JWT).
 * Restriction rules enforce business invariants on resource state.
 *
 * @param builder - The ability builder to define rules on
 * @param user - The user to define rules for
 */
export function defineAllRules(builder: AbilityBuilder<AppAbility>, user: MediaLakeUser): void {
  // Validate user
  if (!isValidUser(user)) {
    return;
  }

  // Normalize user to ensure arrays exist
  const normalizedUser = normalizeUser(user);

  // 1. Apply grant rules from permission sets (scopes)
  definePermissionSetRules(builder, normalizedUser);

  // 2. Platform super-admins (the `*:*` wildcard) hold `manage` on `all` and
  //    intentionally bypass business restrictions (e.g. processing/published
  //    status guards). Skipping the restriction modules lets `manage all`
  //    apply unconditionally — otherwise the scoped `cannot` rules would
  //    override it for matching instances.
  if (normalizedUser.scopes.includes('*:*')) {
    return;
  }

  // 3. Apply restriction rules from each domain module
  defineAssetRestrictions(builder, normalizedUser);
  defineCollectionRestrictions(builder, normalizedUser);
  defineWorkflowRestrictions(builder, normalizedUser);
  defineUserRestrictions(builder, normalizedUser);
  definePipelineRestrictions(builder, normalizedUser);
}

// Re-export for testing
export { definePermissionSetRules } from './permissionSet.rules';
export { defineAssetRestrictions } from './asset.restrictions';
export { defineCollectionRestrictions } from './collection.restrictions';
export { defineWorkflowRestrictions } from './workflow.restrictions';
export { defineUserRestrictions } from './user.restrictions';
export { definePipelineRestrictions } from './pipeline.restrictions';
