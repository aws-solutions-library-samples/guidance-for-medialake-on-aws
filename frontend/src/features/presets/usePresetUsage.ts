/**
 * "How many pipelines use this preset?".
 *
 * ## Why this is informational and not a gate
 *
 * The original requirement was "usage count consulted on delete/deprecate, mirroring
 * `count_pipeline_usage` for node definitions". That mirror stopped being the right
 * behaviour when delete became a **tombstone** (decision 2). Deleting a node definition
 * breaks every deployed pipeline that pins it, which is why that count *blocks*. Deleting
 * a preset breaks nothing: the pipeline keeps its resolved configuration (snapshot
 * semantics), and the tombstone means a provenance chip can still name what was applied.
 * So a block here would refuse a safe operation, and the count's real job is to tell the
 * person doing it what they are about to affect.
 *
 * ## Why it counts rows rather than reading a total
 *
 * The pipelines list response carries no total — `search_pipelines` discards
 * `hits.total`. Adding one means either changing that method's return signature (every
 * caller) or extracting its filter-building to share with a `size=0` count query, on the
 * hot path of the pipelines domain's core read. That is a lot of blast radius for a
 * number in a confirmation dialog.
 *
 * So this asks for a bounded page and counts what comes back, and is HONEST about the
 * bound: a full page reports `atLeast: true` and the UI says "50+". For the realistic
 * case — a preset used by a handful of pipelines — the number is exact. The exhaustive
 * answer was already one click away before this existed (the "used by" link on the
 * detail drawer) and still is; this only saves the click at the moment it matters.
 *
 * @module features/presets/usePresetUsage
 */

import { usePipelines } from '@/features/pipelines/api';
import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';

/**
 * The page size, which is also the point at which the count stops being exact.
 *
 * Deliberately larger than any plausible real usage: a preset referenced by more than 50
 * pipelines is a fleet-wide decision that wants the full filtered list, not a number in a
 * modal.
 */
export const USAGE_PAGE_SIZE = 50;

export interface PresetUsage {
  /** Pipelines referencing this preset, capped at {@link USAGE_PAGE_SIZE}. */
  count: number;
  /** True when the cap was hit, so `count` is a floor rather than the total. */
  atLeast: boolean;
  isLoading: boolean;
  /** True when the count could not be read — the caller must not render a 0. */
  isError: boolean;
}

/**
 * Count the pipelines whose nodes were configured from `preset`.
 *
 * Queries on the exact `presetId@origin` pair the search projection stores, so a tenant
 * copy is never counted as usage of the shared preset it came from.
 */
export function usePresetUsage(preset: NodePreset, enabled = true): PresetUsage {
  const query = usePipelines(
    { usesPreset: `${preset.presetId}@${preset.origin}`, pageSize: USAGE_PAGE_SIZE },
    { enabled }
  );

  const count = query.data?.length ?? 0;
  return {
    count,
    atLeast: count >= USAGE_PAGE_SIZE,
    isLoading: query.isLoading,
    // An error must NOT read as "nothing uses this preset" — that is the one wrong
    // answer here, because it is also the reassuring one.
    isError: query.isError,
  };
}
