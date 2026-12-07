/**
 * The one place that decides whether to show node-level update chips for a
 * pipeline, given its template answer. Pure; shared by the pipelines list and
 * the canvas so the two cannot disagree.
 *
 * The rule: a pipeline built FROM a template that is CURRENT should
 * not nudge about individual node versions — the way to move those nodes is a
 * new template version, and a node chip would point at the wrong remedy. Every
 * other case shows node updates:
 *
 * - hand-built pipeline (no source template) → the tenant owns the nodes.
 * - template-derived but a newer template exists → the template chip is the
 *   nudge; node chips are suppressed so the two do not compete (the template
 *   update carries the node changes).
 * - template-derived but the source is gone (`source_unavailable`) → the
 *   template path is dead, so node updates are the only remedy left.
 *
 * This combines two answers each owned by its domain (templates, nodes); it does
 * not re-implement lineage or targeting, so it is presentation logic, not the
 * AR30 anti-pattern.
 */
import type { UpdateAvailabilityState } from './updateAvailability';

/**
 * The core rule, expressed over the template `state` alone: show node updates
 * unless the template is the live remedy path (`current` or `update_available`).
 *
 * `no_lineage` (hand-built), `source_unavailable` (template gone), and unknown
 * all show node updates.
 */
export function shouldShowNodeUpdatesForState(
  templateState: UpdateAvailabilityState | undefined
): boolean {
  return !(templateState === 'current' || templateState === 'update_available');
}

/**
 * @param sourceTemplateId the pipeline's template lineage (null/undefined = hand-built).
 * @param templateState the pipeline's template update-availability `state`, if known.
 */
export function shouldShowNodeUpdates(
  sourceTemplateId: string | null | undefined,
  templateState: UpdateAvailabilityState | undefined
): boolean {
  // Hand-built: no template to defer to, regardless of state.
  if (!sourceTemplateId) return true;
  return shouldShowNodeUpdatesForState(templateState);
}

/** Whether the template chip itself should show for this pipeline. */
export function shouldShowTemplateChip(
  templateState: UpdateAvailabilityState | undefined
): boolean {
  return templateState === 'update_available';
}
