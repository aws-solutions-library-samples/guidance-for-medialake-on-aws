import { PURPOSE_LABELS, splitPurpose } from '@/shared/utils/purpose';

import type { SelectOption } from '../api/nodeTypes';

/**
 * Canonical representation-purpose vocabulary for the Representation Register node.
 *
 * Derived from `PURPOSE_LABELS` in `shared/utils/purpose.ts` rather than restated
 * here. Two hand-maintained lists of the same values is how the picker ends
 * up offering a purpose the Files deck cannot label — and, worse, how it ends up
 * offering one the backend resolver refuses.
 */
export const REPRESENTATION_TYPE_OPTIONS: SelectOption[] = PURPOSE_LABELS.map(([value, label]) => ({
  value,
  label,
}));

/**
 * Purpose TYPES that cannot be promoted onto a `source/original` representation —
 * they require a derived (new-bytes) representation.
 *
 * Mirrors the backend guardrail in `backend/src/assets/domain/purposes.py`
 * (`TYPES_INCOMPATIBLE_WITH_SOURCE`). Checked at the TYPE level, so a new master
 * subtype is covered the day it is registered rather than the day someone
 * remembers to add it here — which is the whole reason purposes gained a type.
 */
export const TYPES_REQUIRING_DERIVE: ReadonlySet<string> = new Set(['master']);

/** True when any selected purpose requires Derive mode. */
export function selectionRequiresDerive(selected: string[]): boolean {
  return selected.some((purpose) => TYPES_REQUIRING_DERIVE.has(splitPurpose(purpose).type));
}
