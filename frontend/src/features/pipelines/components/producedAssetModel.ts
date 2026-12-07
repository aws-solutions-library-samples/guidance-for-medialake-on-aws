/**
 * producedAssetModel — pure logic behind the produced-asset chips.
 *
 * Kept out of the component (same split as `stepInspectorModel`) so the parts
 * that actually matter — what a link points at, how an artifact is labelled — are
 * testable without mounting anything.
 */

import { representationLabel } from '@/shared/utils/purpose';
import type { ProducedAssetRef } from '../types';

/**
 * Deep link to a representation (and optionally one component) inside the asset's
 * Files deck.
 *
 * Mirrors the step deep link on the executions routes (`?executionId=&step=`):
 * the target is named in the URL, so the link is shareable and lands on the exact
 * thing rather than just the containing page. A ref with no representation — a
 * net-new asset — links to the asset itself, because there is no variant to point
 * at.
 */
export function producedAssetHref(ref: ProducedAssetRef, componentId?: string): string {
  const params = new URLSearchParams();
  if (ref.representationId) params.set('rep', ref.representationId);
  if (componentId) params.set('comp', componentId);
  const query = params.toString();
  return `/assets/${encodeURIComponent(ref.assetId)}${query ? `?${query}` : ''}`;
}

/** "made by <step>" → that step's inspector, opened on its logs. */
export function producedByStepHref(executionId: string, stepName: string): string {
  const params = new URLSearchParams({ executionId, step: stepName, tab: 'logs' });
  return `/workflows/executions?${params.toString()}`;
}

/**
 * The display name for a produced artifact's representation.
 *
 * Falls back to the representation id when the ref carries no purposes. An id is
 * ugly but honest; a blank label just looks broken.
 */
export function producedRepName(ref: ProducedAssetRef): string | undefined {
  return representationLabel(ref.purposes) || ref.representationId;
}

/**
 * A stable React key for one artifact.
 *
 * Includes the version id because two versions of one representation are DISTINCT
 * artifacts — keying on the representation alone would collapse two of its
 * versions into one row.
 */
export function producedRefKey(ref: ProducedAssetRef): string {
  return `${ref.assetId}:${ref.representationId ?? ''}:${ref.versionId ?? ''}`;
}

/** Produced refs belonging to one asset (the asset-detail Pipelines lens). */
export function producedForAsset(
  refs: ProducedAssetRef[] | undefined,
  assetId: string | undefined
): ProducedAssetRef[] {
  if (!assetId) return [];
  return (refs ?? []).filter((ref) => ref.assetId === assetId);
}
