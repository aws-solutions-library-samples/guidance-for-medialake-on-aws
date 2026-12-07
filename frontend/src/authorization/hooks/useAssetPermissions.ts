/**
 * useAssetPermissions Hook
 *
 * Domain-specific hook for Asset permission checks.
 */

import { useMemo, useCallback } from 'react';
import { useAbility } from '@casl/react';
import { AbilityContext } from '../ability';
import { Actions, Subjects } from '../constants';
import type { AppAbility, AssetInstance, UseAssetPermissionsReturn } from '../types';

/**
 * Ensures an asset object has __typename for CASL condition matching.
 */
function ensureTypename(asset: Partial<AssetInstance> & { id: string }): AssetInstance {
  return {
    __typename: 'Asset',
    ...asset,
  } as AssetInstance;
}

/**
 * Hook for Asset-specific permission checks.
 *
 * @returns Asset permission flags and instance check functions
 *
 * @example
 * const { canRead, canCreate, canUpdateThis, canPublishThis } = useAssetPermissions();
 *
 * if (canUpdateThis(asset)) {
 *   // Show edit button
 * }
 */
export function useAssetPermissions(): UseAssetPermissionsReturn {
  const ability = useAbility(AbilityContext) as AppAbility;

  // Type-based permission flags (memoized for stability)
  const typePermissions = useMemo(
    () => ({
      canRead: ability.can(Actions.READ, Subjects.ASSET),
      canCreate: ability.can(Actions.CREATE, Subjects.ASSET),
      canUpdate: ability.can(Actions.UPDATE, Subjects.ASSET),
      canDelete: ability.can(Actions.DELETE, Subjects.ASSET),
      canPublish: ability.can(Actions.PUBLISH, Subjects.ASSET),
      canDownload: ability.can(Actions.DOWNLOAD, Subjects.ASSET),
      canArchive: ability.can(Actions.ARCHIVE, Subjects.ASSET),
      canShare: ability.can(Actions.SHARE, Subjects.ASSET),
    }),
    [ability]
  );

  /**
   * Check if can update specific asset instance.
   */
  const canUpdateThis = useCallback(
    (asset: Partial<AssetInstance> & { id: string }): boolean => {
      const typedAsset = ensureTypename(asset);
      return ability.can(Actions.UPDATE, typedAsset as unknown as typeof Subjects.ASSET);
    },
    [ability]
  );

  /**
   * Check if can delete specific asset instance.
   */
  const canDeleteThis = useCallback(
    (asset: Partial<AssetInstance> & { id: string }): boolean => {
      const typedAsset = ensureTypename(asset);
      return ability.can(Actions.DELETE, typedAsset as unknown as typeof Subjects.ASSET);
    },
    [ability]
  );

  /**
   * Check if can publish specific asset instance.
   */
  const canPublishThis = useCallback(
    (asset: Partial<AssetInstance> & { id: string }): boolean => {
      const typedAsset = ensureTypename(asset);
      return ability.can(Actions.PUBLISH, typedAsset as unknown as typeof Subjects.ASSET);
    },
    [ability]
  );

  /**
   * Check if can update specific field on assets.
   */
  const canUpdateField = useCallback(
    (field: string): boolean => {
      return ability.can(Actions.UPDATE, Subjects.ASSET, field);
    },
    [ability]
  );

  return {
    ...typePermissions,
    canUpdateThis,
    canDeleteThis,
    canPublishThis,
    canUpdateField,
  };
}

/**
 * Storage tiering: moving bytes to another tier needs
 * `assets:tier` (Admin by default); retrieving offline bytes rides `assets:restore`.
 */
export function useStorageTieringPermissions(): { canTier: boolean; canRetrieve: boolean } {
  const ability = useAbility(AbilityContext) as AppAbility;
  return useMemo(
    () => ({
      canTier: ability.can(Actions.TIER, Subjects.ASSET),
      canRetrieve: ability.can(Actions.RESTORE, Subjects.ASSET),
    }),
    [ability]
  );
}
