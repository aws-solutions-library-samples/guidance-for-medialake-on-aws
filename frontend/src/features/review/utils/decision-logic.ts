/**
 * Pure decision-flow logic.
 *
 * The running per-segment aggregate preview and client-side checklist
 * gating. These mirror the backend's `aggregate_segment_status` and
 * `_require_checklist_complete` so the UI can preview the outcome and enable/
 * disable actions before the network round-trip. The server remains
 * authoritative; this is preview + gating only.
 */

import type {
  Review,
  ReviewStatus,
  ReviewType,
  SubjectDecision,
  SubjectDecisionState,
} from '../types/review';

/** A checklist item's checked/unchecked state as tracked client-side. */
export interface ChecklistItemState {
  itemId: string;
  checked: boolean;
}

/**
 * The aggregate status a segmented review would take if every segment were
 * decided as currently shown:
 *   all approved → `approved`; all rejected → `rejected`; mixed → `partially_approved`.
 * Returns `null` while any segment is still `undecided` (no aggregate yet).
 */
export function aggregateSegmentStatus(
  segmentStates: Record<string, SubjectDecisionState>
): Extract<ReviewStatus, 'approved' | 'rejected' | 'partially_approved'> | null {
  const decisions = Object.values(segmentStates).map((s) => s.decision);
  if (decisions.length === 0) return null;
  if (decisions.some((d) => d === 'undecided')) return null;
  const allApproved = decisions.every((d) => d === 'approved');
  if (allApproved) return 'approved';
  const allRejected = decisions.every((d) => d === 'rejected');
  if (allRejected) return 'rejected';
  return 'partially_approved';
}

/** Count segment states by decision, for the panel's running summary. */
export function segmentDecisionTally(
  segmentStates: Record<string, SubjectDecisionState>
): Record<SubjectDecision, number> {
  const tally: Record<SubjectDecision, number> = { undecided: 0, approved: 0, rejected: 0 };
  for (const state of Object.values(segmentStates)) {
    tally[state.decision] += 1;
  }
  return tally;
}

/** Whether every segment in `segmentStates` has a non-`undecided` decision. */
export function allSegmentsDecided(segmentStates: Record<string, SubjectDecisionState>): boolean {
  const decisions = Object.values(segmentStates);
  return decisions.length > 0 && decisions.every((s) => s.decision !== 'undecided');
}

/**
 * The required checklist item ids still unchecked. Empty when the
 * review type has no checklist or does not require one.
 */
export function missingRequiredChecklistItems(
  reviewType: ReviewType | null | undefined,
  checklist: ChecklistItemState[]
): string[] {
  if (!reviewType || !reviewType.requiresChecklist) return [];
  const checked = new Set(checklist.filter((c) => c.checked).map((c) => c.itemId));
  return reviewType.checklistItems
    .filter((item) => item.required && !checked.has(item.id))
    .map((item) => item.id);
}

/**
 * Whether a gated decision (`approve` / `request_changes`) may be submitted
 * client-side: all required checklist items are checked. `reject` is
 * NOT gated by the checklist server-side, so callers pass `gated: false` for it.
 */
export function isChecklistSatisfied(
  reviewType: ReviewType | null | undefined,
  checklist: ChecklistItemState[]
): boolean {
  return missingRequiredChecklistItems(reviewType, checklist).length === 0;
}

/** Terminal statuses that freeze the decision flow (mirrors backend `is_terminal`). */
const TERMINAL_STATUSES: ReadonlySet<ReviewStatus> = new Set<ReviewStatus>([
  'approved',
  'rejected',
  'partially_approved',
  'changes_requested',
  'timed_out',
  'cancelled',
]);

/** Whether the review is in a terminal (read-only) state. */
export function isTerminalStatus(status: ReviewStatus): boolean {
  return TERMINAL_STATUSES.has(status);
}

/** Whether `review` is segmented (any asset carries subjects). */
export function isSegmented(review: Pick<Review, 'assets' | 'hasSegments'>): boolean {
  if (review.hasSegments) return true;
  return (review.assets ?? []).some((a) => (a.subjects?.length ?? 0) > 0);
}
