/**
 * Pure rules for a collection's type actions: which are allowed for the caller, why one is
 * disabled, and where a link target goes. No React, no I/O: the hook and the slot renderer
 * both read from here, so the rules are tested once.
 */

import { mapBackendPermission } from '@/authorization/utils/permissionMapping';
import type { ActionSlot, CollectionSummary, TypeAction } from '../types';

/** What the ability needs to know about a collection: its level and the caller's tenant. */
export type ActionSubject = Pick<CollectionSummary, 'id' | 'myLevel' | 'canDelete'> & {
  tenantId: string;
};

/** The permission an item action also needs: running on items reads the item list. */
export const ITEM_ACTION_REQUIRES = 'collections.items:list';

/** Slots whose actions act on items rather than on the whole collection. */
export const ITEM_SLOTS: readonly ActionSlot[] = ['itemMenu', 'bulkBar'];

/** Why an action is disabled. The slot renderer turns each reason into a tooltip. */
export type DisabledReason = 'permission' | 'selection';

export interface ResolvedAction {
  action: TypeAction;
  /** The permission the caller lacks; set when `reason` is `permission`. */
  missing?: string;
  isDisabled: boolean;
  reason?: DisabledReason;
}

/** The ability question CASL answers: an action on an instance carrying the caller's level. */
export type CanFn = (action: string, subject: object) => boolean;

/**
 * Does the caller hold one backend permission (`collections.items:list`) on this collection?
 * Asks CASL with an instance typed as the permission's subject, so the type-level scope and
 * the instance-level restriction (`myPermission`) both apply. A permission the frontend has no
 * subject for fails closed.
 */
export function holdsPermission(
  can: CanFn,
  collection: ActionSubject,
  permission: string
): boolean {
  const mapped = mapBackendPermission(permission);
  if (!mapped) return false;
  return can(mapped.action, {
    __typename: mapped.subject,
    id: collection.id,
    tenantId: collection.tenantId,
    myLevel: collection.myLevel,
    canDelete: collection.canDelete,
  });
}

/** The first permission an action needs that the caller lacks, or null when none. */
export function missingPermission(
  can: CanFn,
  collection: ActionSubject,
  action: TypeAction,
  slot: ActionSlot
): string | null {
  const needed = ITEM_SLOTS.includes(slot)
    ? [action.requires, ITEM_ACTION_REQUIRES]
    : [action.requires];
  return needed.find((permission) => !holdsPermission(can, collection, permission)) ?? null;
}

/** True when the action sends the selected items, so it cannot run on an empty selection. */
export function needsSelection(action: TypeAction, slot: ActionSlot): boolean {
  if (action.target.kind !== 'pipeline') return false;
  return action.target.input === 'items' || ITEM_SLOTS.includes(slot);
}

/** Resolve one slot's actions for the caller and the current selection (ref keys). */
export function resolveSlot(
  actions: readonly TypeAction[],
  slot: ActionSlot,
  collection: ActionSubject,
  can: CanFn,
  selection: readonly string[]
): ResolvedAction[] {
  return actions.map((action) => {
    const missing = missingPermission(can, collection, action, slot);
    if (missing) return { action, missing, isDisabled: true, reason: 'permission' as const };
    if (needsSelection(action, slot) && selection.length === 0) {
      return { action, isDisabled: true, reason: 'selection' as const };
    }
    return { action, isDisabled: false };
  });
}

/** A link target must stay inside the app: one leading slash, no scheme, no host. */
export function isInternalRoute(route: string): boolean {
  return route.startsWith('/') && !route.startsWith('//') && !route.includes('://');
}

/** Fill the `{collectionId}` placeholder of a link target. */
export function linkPath(route: string, collectionId: string): string {
  return route.split('{collectionId}').join(encodeURIComponent(collectionId));
}
