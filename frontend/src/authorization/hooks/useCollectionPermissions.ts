/**
 * useCollectionPermissions Hook
 *
 * Domain-specific hook for Collection permission checks.
 *
 * Two layers answer every question, and both must say yes:
 *
 * 1. the TYPE level: the caller's permission sets (`collections.grants:add`,
 *    `collections.items:add`, `collections.rules:write`, ...), and
 * 2. the INSTANCE level: what the API reports about the caller on that one collection
 *    (`myPermission.level` and `canDelete`), applied by `collection.restrictions`.
 *
 * Sub-resource questions (items, rules, grants) ask the ability with an instance re-typed
 * as that subject, so the right permission set and the right level restriction both apply.
 */

import { useMemo, useCallback } from 'react';
import { useAbility } from '@casl/react';
import { AbilityContext } from '../ability';
import { Actions, Subjects } from '../constants';
import type { AppAbility, CollectionInstance, UseCollectionPermissionsReturn } from '../types';

type SubResource =
  | typeof Subjects.COLLECTION_ITEM
  | typeof Subjects.COLLECTION_RULE
  | typeof Subjects.COLLECTION_GRANT;

/** The same collection facts, typed as another subject so CASL matches that subject's rules. */
export function asSubject(collection: CollectionInstance, subject: SubResource) {
  return { ...collection, __typename: subject };
}

/**
 * Hook for Collection-specific permission checks.
 *
 * @example
 * const { canManageGrantsOf, canChangeItemsOf } = useCollectionPermissions();
 *
 * if (canManageGrantsOf(instance)) {
 *   // Show the sharing controls
 * }
 */
export function useCollectionPermissions(): UseCollectionPermissionsReturn {
  const ability = useAbility(AbilityContext) as AppAbility;

  const typePermissions = useMemo(
    () => ({
      canRead: ability.can(Actions.READ, Subjects.COLLECTION),
      canCreate: ability.can(Actions.CREATE, Subjects.COLLECTION),
      canUpdate: ability.can(Actions.UPDATE, Subjects.COLLECTION),
      canDelete: ability.can(Actions.DELETE, Subjects.COLLECTION),
      canAddGrant: ability.can(Actions.ADD, Subjects.COLLECTION_GRANT),
      canRemoveGrant: ability.can(Actions.REMOVE, Subjects.COLLECTION_GRANT),
      canAddItem: ability.can(Actions.ADD, Subjects.COLLECTION_ITEM),
      canWriteRules: ability.can(Actions.WRITE, Subjects.COLLECTION_RULE),
      canAdmin: ability.can(Actions.ADMIN, Subjects.COLLECTION),
    }),
    [ability]
  );

  const canUpdateThis = useCallback(
    (collection: CollectionInstance): boolean =>
      ability.can(Actions.UPDATE, collection as unknown as typeof Subjects.COLLECTION),
    [ability]
  );

  const canDeleteThis = useCallback(
    (collection: CollectionInstance): boolean =>
      ability.can(Actions.DELETE, collection as unknown as typeof Subjects.COLLECTION),
    [ability]
  );

  const canManageGrantsOf = useCallback(
    (collection: CollectionInstance): boolean => {
      const grant = asSubject(collection, Subjects.COLLECTION_GRANT);
      return (
        ability.can(Actions.ADD, grant as unknown as typeof Subjects.COLLECTION_GRANT) &&
        ability.can(Actions.REMOVE, grant as unknown as typeof Subjects.COLLECTION_GRANT)
      );
    },
    [ability]
  );

  const canChangeItemsOf = useCallback(
    (collection: CollectionInstance): boolean => {
      const item = asSubject(collection, Subjects.COLLECTION_ITEM);
      return (
        ability.can(Actions.ADD, item as unknown as typeof Subjects.COLLECTION_ITEM) &&
        ability.can(Actions.REMOVE, item as unknown as typeof Subjects.COLLECTION_ITEM)
      );
    },
    [ability]
  );

  const canWriteRulesOf = useCallback(
    (collection: CollectionInstance): boolean =>
      ability.can(
        Actions.WRITE,
        asSubject(
          collection,
          Subjects.COLLECTION_RULE
        ) as unknown as typeof Subjects.COLLECTION_RULE
      ),
    [ability]
  );

  const canUpdateField = useCallback(
    (field: string): boolean => ability.can(Actions.UPDATE, Subjects.COLLECTION, field),
    [ability]
  );

  return {
    ...typePermissions,
    canUpdateThis,
    canDeleteThis,
    canManageGrantsOf,
    canChangeItemsOf,
    canWriteRulesOf,
    canUpdateField,
  };
}
