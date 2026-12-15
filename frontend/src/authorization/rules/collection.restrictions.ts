/**
 * Collection Restriction Rules
 *
 * Grant logic is handled by definePermissionSetRules (permission-set-driven, type level).
 * These are the instance-level restrictions, keyed on what the API reports about the caller
 * on one collection (`myPermission`), not on a visibility field:
 *
 * - `myLevel` (viewer, contributor, editor, admin, owner) comes from grants, inheritance,
 *   ownership and team roles, all resolved by the server's one access rule.
 * - `canDelete` is true only for the owner, the owning team's admin and a tenant admin.
 *   A grant never confers it.
 *
 * The thresholds mirror `auth/custom_authorizer/collection_access.py`: contributor adds and
 * removes items, editor edits and writes rules, admin manages grants. The rules are
 * cannot-only and fail closed: an instance without `myLevel` matches every `$nin` and so is
 * refused. Reading needs no restriction, because the server returns only readable collections.
 *
 * The sub-resource subjects (CollectionItem, CollectionRule, CollectionGrant) are matched
 * with instances whose `__typename` is that subject; see `asSubject` in the hook.
 */

import type { AbilityBuilder } from '@casl/ability';
import { Actions, Subjects, COLLECTION_LEVELS_ALLOWED } from '../constants';
import type { AppAbility } from '../types';

export function defineCollectionRestrictions(builder: AbilityBuilder<AppAbility>): void {
  const { cannot } = builder;
  const notAllowed = (levels: readonly string[]) => ({ myLevel: { $nin: [...levels] } });

  // Edit the collection, move it, change its metadata and cover.
  cannot(Actions.UPDATE, Subjects.COLLECTION, notAllowed(COLLECTION_LEVELS_ALLOWED.edit));

  // Delete and recover are never derived from a grant.
  cannot(Actions.DELETE, Subjects.COLLECTION, { canDelete: { $ne: true } });

  // Items: contributor and up.
  cannot(Actions.ADD, Subjects.COLLECTION_ITEM, notAllowed(COLLECTION_LEVELS_ALLOWED.contribute));
  cannot(
    Actions.REMOVE,
    Subjects.COLLECTION_ITEM,
    notAllowed(COLLECTION_LEVELS_ALLOWED.contribute)
  );

  // Rules: editor and up.
  cannot(Actions.WRITE, Subjects.COLLECTION_RULE, notAllowed(COLLECTION_LEVELS_ALLOWED.edit));

  // Grants: admin and up.
  cannot(Actions.ADD, Subjects.COLLECTION_GRANT, notAllowed(COLLECTION_LEVELS_ALLOWED.share));
  cannot(Actions.REMOVE, Subjects.COLLECTION_GRANT, notAllowed(COLLECTION_LEVELS_ALLOWED.share));
}
