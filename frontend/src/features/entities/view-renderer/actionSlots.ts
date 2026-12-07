/**
 * Reading the server-evaluated action set — pure functions, so "what renders here" is
 * table-testable without a DOM.
 *
 * ## The one rule this module enforces
 *
 * **The definition is not the source of truth for what to draw.** `summary.actionSlots`
 * is. Before action slots the header menu was built from `body.actions` and gated on a
 * single tenant-wide boolean, which meant a definition binding a workflow that had since
 * been deleted still drew a menu item for it, which must never happen. The server now
 * does the intersection — platform authz ∩ the author's visibility rules ∩ workflow
 * existence — so the client's whole job is to group the survivors by placement.
 *
 * Nothing here consults `ViewDefinitionBody.actions`. If a slot is in the body and not in
 * the summary, it is withheld and must not render; if it is in the summary the server has
 * already said yes. That asymmetry is the point, and it is why
 * {@link boundHeaderWorkflows} in `headerAffordances.ts` is now a legacy read kept only
 * for the tests that pinned it — see that file.
 *
 * ## Fail-closed, and the two shapes of "nothing"
 *
 * `actionSlots` is optional on the client type: a deployment predating action slots sends no
 * key at all. `undefined` and `[]` are both "offer nothing", so every function here
 * returns an empty array for either — a renderer never has to distinguish them, and the
 * AC's "empty slots render nothing" holds on old and new deployments alike.
 *
 * `.ts`, not `.tsx`: pure functions only.
 */

import type { ContextSummary, ContextSummaryActionSlot } from '../api';

/** The placements a v1 renderer draws, in UX-contract order. */
export const ACTION_PLACEMENTS = ['header', 'section', 'row', 'selection'] as const;

export type ActionPlacement = (typeof ACTION_PLACEMENTS)[number];

/**
 * Every offered slot, or `[]`.
 *
 * Defensive about the ARRAY as well as the key: this crosses a network boundary, and a
 * proxy or a mocked fixture that answers `actionSlots: null` must produce an empty page
 * rather than a `TypeError` inside `.filter`.
 */
export function offeredSlots(summary: ContextSummary | undefined): ContextSummaryActionSlot[] {
  const slots = summary?.actionSlots;
  return Array.isArray(slots) ? slots : [];
}

/**
 * The slots for one placement, in server order.
 *
 * Server order is definition order, which is the order the author arranged them in — so
 * the menu reads the way the author wrote it. No client-side sort: re-sorting by label
 * would silently override an author's sequencing, and sorting by `workflowId` would be
 * arbitrary.
 */
export function slotsForPlacement(
  summary: ContextSummary | undefined,
  placement: ActionPlacement
): ContextSummaryActionSlot[] {
  return offeredSlots(summary).filter((slot) => slot.placement === placement);
}

/**
 * The slots a specific SECTION owns at one placement.
 *
 * `sectionId` is compared exactly and a slot without one never matches, so a malformed
 * entry cannot leak into every section's toolbar. `header` is not a section-bearing
 * placement and is rejected at the type level rather than silently returning `[]`.
 */
export function slotsForSection(
  summary: ContextSummary | undefined,
  placement: Exclude<ActionPlacement, 'header'>,
  sectionId: string | undefined
): ContextSummaryActionSlot[] {
  if (!sectionId) return [];
  return slotsForPlacement(summary, placement).filter((slot) => slot.sectionId === sectionId);
}

/**
 * The label to render for a slot: the author's, else the workflow id.
 *
 * The id is a poor label and a deliberate one — it is what the author bound, so it is
 * always meaningful to whoever wrote the definition, and it is never empty. Rendering a
 * translated placeholder like "Untitled workflow" instead would hide which workflow the
 * item runs, on the one control where that is the only thing worth knowing.
 *
 * Returned as plain text for a component's children, so React escapes it and it
 * appears as entered.
 */
export function slotLabel(slot: ContextSummaryActionSlot): string {
  const label = slot.label?.trim();
  return label ? label : slot.workflowId;
}

/**
 * Whether ANY placement offers something.
 *
 * For a host that needs to decide between mounting a container and mounting nothing —
 * the AC's "empty slots render nothing" means no empty toolbar, so the container has to
 * be conditional, not merely empty.
 */
export function hasAnySlot(summary: ContextSummary | undefined): boolean {
  return offeredSlots(summary).length > 0;
}

/**
 * A stable React key for a slot.
 *
 * `slotId` is already unique within one summary (it embeds the definition index), so this
 * is a rename rather than a computation — and having the rename means a call site never
 * has to decide whether `workflowId` would do. It would not: a definition may legally
 * bind the same workflow twice with different labels.
 */
export function slotKey(slot: ContextSummaryActionSlot): string {
  return slot.slotId;
}
