/**
 * Pipeline Restriction Rules
 *
 * Defines instance-level restrictions for Pipeline resources.
 * Grant logic is handled by definePermissionSetRules (permission-set-driven).
 *
 * Pipeline authorization is now fully handled by the Custom Authorizer
 * via route-based permission evaluation. This module exists for any
 * future frontend-only instance-level restrictions.
 */

import type { AbilityBuilder } from '@casl/ability';
import type { MediaLakeUser, AppAbility } from '../types';

/**
 * Defines pipeline restriction rules (cannot-only).
 *
 * Currently no instance-level restrictions are needed for pipelines.
 * The Custom Authorizer handles all pipeline permission checks.
 *
 * @param _builder - The ability builder to define rules on
 * @param _user - The user to define rules for
 */
export function definePipelineRestrictions(
  builder: AbilityBuilder<AppAbility>,
  user: MediaLakeUser
): void {
  // No instance-level restrictions for pipelines at this time.
  // Pipeline authorization is handled by the Custom Authorizer.
  void builder;
  void user;
}
