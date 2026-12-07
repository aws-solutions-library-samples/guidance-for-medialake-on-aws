/**
 * Asset Restriction Rules
 *
 * Defines instance-level restrictions for Asset resources based on asset status.
 * Grant logic is handled by definePermissionSetRules (permission-set-driven).
 */

import type { AbilityBuilder } from '@casl/ability';
import { Actions, Subjects, AssetStatus } from '../constants';
import type { MediaLakeUser, AppAbility } from '../types';

/**
 * Defines asset restriction rules (cannot-only).
 *
 * These restrictions apply regardless of what permissions the user has
 * via permission sets — they enforce business invariants on asset state.
 *
 * @param builder - The ability builder to define rules on
 * @param user - The user to define rules for
 */
export function defineAssetRestrictions(
  builder: AbilityBuilder<AppAbility>,
  user: MediaLakeUser
): void {
  const { cannot } = builder;
  const { tenantId } = user;

  // Processing assets cannot be updated or deleted by anyone
  cannot(Actions.UPDATE, Subjects.ASSET, {
    tenantId,
    status: AssetStatus.PROCESSING,
  });
  cannot(Actions.DELETE, Subjects.ASSET, {
    tenantId,
    status: AssetStatus.PROCESSING,
  });

  // Draft and error assets cannot be published
  cannot(Actions.PUBLISH, Subjects.ASSET, {
    tenantId,
    status: AssetStatus.DRAFT,
  });
  cannot(Actions.PUBLISH, Subjects.ASSET, {
    tenantId,
    status: AssetStatus.ERROR,
  });

  // Published assets cannot be deleted (enforced for all users)
  cannot(Actions.DELETE, Subjects.ASSET, {
    tenantId,
    status: AssetStatus.PUBLISHED,
  });
}
