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
 * Which authored field paths carry a CLOSED identity vocabulary, and which label
 * family translates each one.
 *
 * The three identity enums are stored raw (`human_person`, `unverified`) because
 * they are contract values, not prose — so a card that renders a Presentation
 * Block column verbatim shows `human_person` to a reader. This is the map from
 * "the author named this field" to "translate its value with this key family".
 *
 * Keyed on the BARE field name; a dotted `namespace.field` binding is reduced to
 * its last segment by the caller, the same reduction the column LABEL already
 * uses. Anything absent from this map is passed through untouched — a tenant's
 * own `status` field is not the platform's `lifecycleState` and must not be
 * translated as if it were.
 */
const IDENTITY_VALUE_LABEL_KEY: Record<string, (value: string) => string> = {
  identityKind: (value) => `IDENTITY.KIND.${value.toUpperCase()}`,
  verificationState: (value) => `IDENTITY.VERIFICATION.${value.toUpperCase()}`,
  lifecycleState: (value) => `IDENTITY.LIFECYCLE.${value.toUpperCase()}`,
  // `live` / `final` of an interview analysed from a live source (interview-entity-type
  // 2.0.0 lists it as a column); the same words as its badge.
  analysisStatus: (value) => `ANALYSIS_STATUS.${value.toUpperCase()}`,
};

/**
 * Build the card's value formatter: raw identity enums in, friendly labels out.
 *
 * `translate` is the caller's `t` bound to the `entities` namespace. A key that
 * does not resolve returns the RAW value rather than the key itself — a card
 * showing `IDENTITY.KIND.SOMETHING_NEW` is worse than one showing
 * `something_new`, and a backend that adds a vocabulary member before the
 * frontend ships its label is a real sequence.
 *
 * A multi-valued column (`aliases`) arrives already joined by
 * `COLUMN_LIST_SEPARATOR`, so it is left alone: joined free text is not an enum.
 */
export function entityColumnValueFormatter(
  translate: (key: string) => string
): (path: string, value: string) => string {
  return (path, value) => {
    const field = path.includes('.') ? (path.split('.').pop() ?? path) : path;
    const keyFor = IDENTITY_VALUE_LABEL_KEY[field];
    if (!keyFor) return value;
    const key = keyFor(value);
    const label = translate(key);
    // i18next returns the key unchanged on a miss.
    return label === key || label === '' ? value : label;
  };
}
