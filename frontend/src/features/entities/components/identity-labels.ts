/**
 * Identity label keys and badge colours — pure, no components.
 *
 * Separate from `IdentityBadges.tsx` so that file exports only a component:
 * mixing a component and a helper in one module breaks Fast Refresh for the whole
 * file, and both of these are needed by the card projection, which cannot import
 * the component at all (the card system takes a `badgeVariant` string, not a
 * node).
 */

import type { BadgeVariant } from '@/shared/components/ui/primitives';
import { formatFieldValue, type FieldFormat } from '@/shared/utils/fieldValue';
import type { IdentityKind, IdentityLifecycleState, IdentityVerificationState } from '../types';

export function identityKindLabelKey(kind: IdentityKind): string {
  return `IDENTITY.KIND.${kind.toUpperCase()}`;
}

export function identityVerificationLabelKey(state: IdentityVerificationState): string {
  return `IDENTITY.VERIFICATION.${state.toUpperCase()}`;
}

export function identityLifecycleLabelKey(state: IdentityLifecycleState): string {
  return `IDENTITY.LIFECYCLE.${state.toUpperCase()}`;
}

/**
 * Verification drives colour because it is the field that says how much to trust
 * the name.
 *
 * `machine_named` is deliberately `warning` rather than neutral: a name a machine
 * chose and nobody checked is not a neutral fact, and rendering it identically to
 * a confirmed one is how an unreviewed guess starts looking like a decision.
 */
export const VERIFICATION_BADGE_VARIANT: Record<IdentityVerificationState, BadgeVariant> = {
  unverified: 'default',
  machine_named: 'warning',
  human_confirmed: 'success',
  disputed: 'danger',
};

/**
 * `draft` is the only lifecycle state worth colouring: it means nobody has
 * identified this yet. `merged` and `archived` are ordinary historical states, and
 * `active` is the norm.
 */
export const LIFECYCLE_BADGE_VARIANT: Record<IdentityLifecycleState, BadgeVariant> = {
  draft: 'warning',
  active: 'default',
  merged: 'default',
  archived: 'default',
};

/**
 * The card's value formatter: a column's value drawn from the catalog format of its field.
 *
 * An enum value is drawn by the catalog's name for it in the user's language, else English, else
 * as stored (`valueNames`, carried by the entity type read), so the identity enums
 * (`human_person`, `unverified`) read as words without any rule keyed by their field names. A
 * number is drawn by its unit; a field the read does not type is shown as written.
 *
 * A multi-valued column (`aliases`) arrives already joined by `COLUMN_LIST_SEPARATOR`, so it is
 * left alone: joined free text is not an enum value.
 */
export function entityColumnValueFormatter(): (
  path: string,
  value: string,
  format?: FieldFormat
) => string {
  return (_path, value, format) => (format ? formatFieldValue(value, format) || value : value);
}
