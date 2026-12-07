/**
 * useCollectionPermissions Hook
 *
 * Domain-specific hook for Collection permission checks.
 * Uses sub-resource subjects (CollectionMember, CollectionItem) instead of compound actions.
 */

import { useMemo, useCallback } from 'react';
import { useAbility } from '@casl/react';
import { AbilityContext } from '../ability';
import { Actions, Subjects } from '../constants';
import type { AppAbility, CollectionInstance, UseCollectionPermissionsReturn } from '../types';

/**
 * Ensures a collection object has __typename for CASL condition matching.
 */
function ensureTypename(
  collection: Partial<CollectionInstance> & { id: string }
): CollectionInstance {
  return {
    __typename: 'Collection',
    ...collection,
  } as CollectionInstance;
}

/**
 * Hook for Collection-specific permission checks.
 *
 * @returns Collection permission flags and instance check functions
 *
 * @example
 * const { canRead, canCreate, canManageMembersOf } = useCollectionPermissions();
 *
 * if (canManageMembersOf(collection)) {
 *   // Show member management UI
 * }
 */
export function useCollectionPermissions(): UseCollectionPermissionsReturn {
  const ability = useAbility(AbilityContext) as AppAbility;

  // Type-based permission flags (memoized for stability)
  const typePermissions = useMemo(
    () => ({
      canRead: ability.can(Actions.READ, Subjects.COLLECTION),
      canCreate: ability.can(Actions.CREATE, Subjects.COLLECTION),
      canUpdate: ability.can(Actions.UPDATE, Subjects.COLLECTION),
      canDelete: ability.can(Actions.DELETE, Subjects.COLLECTION),
      canAddMember: ability.can(Actions.ADD, Subjects.COLLECTION_MEMBER),
      canRemoveMember: ability.can(Actions.REMOVE, Subjects.COLLECTION_MEMBER),
      canAddAsset: ability.can(Actions.ADD, Subjects.COLLECTION_ITEM),
    }),
    [ability]
  );

  /**
   * Check if can update specific collection instance.
   */
  const canUpdateThis = useCallback(
    (collection: Partial<CollectionInstance> & { id: string }): boolean => {
      const typedCollection = ensureTypename(collection);
      return ability.can(Actions.UPDATE, typedCollection as unknown as typeof Subjects.COLLECTION);
    },
    [ability]
  );

  /**
   * Check if can delete specific collection instance.
   */
  const canDeleteThis = useCallback(
    (collection: Partial<CollectionInstance> & { id: string }): boolean => {
      const typedCollection = ensureTypename(collection);
      return ability.can(Actions.DELETE, typedCollection as unknown as typeof Subjects.COLLECTION);
    },
    [ability]
  );

  /**
   * Check if can manage members of specific collection.
   */
  const canManageMembersOf = useCallback(
    (collection: Partial<CollectionInstance> & { id: string }): boolean => {
      const typedCollection = ensureTypename(collection);
      return (
        ability.can(Actions.ADD, typedCollection as unknown as typeof Subjects.COLLECTION_MEMBER) &&
        ability.can(Actions.REMOVE, typedCollection as unknown as typeof Subjects.COLLECTION_MEMBER)
      );
    },
    [ability]
  );

  /**
   * Check if can update specific field on collections.
   */
  const canUpdateField = useCallback(
    (field: string): boolean => {
      return ability.can(Actions.UPDATE, Subjects.COLLECTION, field);
    },
    [ability]
  );

  return {
    ...typePermissions,
    canUpdateThis,
    canDeleteThis,
    canManageMembersOf,
    canUpdateField,
  };
}
