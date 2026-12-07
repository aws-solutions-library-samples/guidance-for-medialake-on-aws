/**
 * Building the per-placement entity-context payload — pure functions, no network.
 *
 * The wire shape is `contracts/entity-workflow-launch/`, and this module is its one
 * producer. Split out from the mutation so the AC's payload table
 *
 * > header/section = entity; row = entity + target ref; selection = entity + asset ids
 *
 * is table-testable without mocking an HTTP client. The contract enforces the same table
 * with conditional `allOf` blocks, so a payload this module builds wrong fails the
 * contract's own conformance suite as well as this feature's.
 *
 * ## Identifiers only
 *
 * A launch carries ids and never resolved content. Two reasons, and the second is the one
 * that would be easy to get wrong: a pipeline runs asynchronously and must read current
 * state through the platform's APIs rather than trusting a snapshot taken at click time;
 * and a payload carrying entity FIELD VALUES would hand a workflow data the *reader*
 * could see but the workflow's execution role may not — a quiet privilege transfer
 * through a JSON blob.
 *
 * ## Why the discriminated union, rather than one optional-everything type
 *
 * `LaunchContext` is a union on `placement`, so a call site that has a row cannot build a
 * selection payload and a call site that has neither cannot build a row payload. The
 * alternative — one interface with `target?` and `assetIds?` — compiles for every call
 * site and pushes the AC's table into a runtime check nobody runs.
 *
 * `.ts`, not `.tsx`: pure functions only.
 */

import type { ContextSummary, ContextSummaryActionSlot } from '../api';

/** The discriminator's constant. Only entity-page launches carry this document. */
export const LAUNCH_SOURCE = 'entity-view';

/** The execution-status surface a launch deep-links to. */
export const EXECUTION_STATUS_ROUTE = '/workflows/executions';

/** What a `row` placement acted on. */
export interface LaunchTarget {
  /**
   * Which kind of thing the row named. A relationship table's row names a counterpart
   * ENTITY; an asset table's row names an ASSET. Explicit so a pipeline never has to
   * infer it from the id's shape.
   */
  kind: 'entity' | 'asset';
  id: string;
  /**
   * The edge the row was rendered from. Included whenever the row has one, because a row
   * IS a relationship in both tables and the same counterpart may be linked twice under
   * different relationship types — so the counterpart id alone does not identify the row
   * the reader clicked.
   */
  relationshipId?: string;
  relationshipType?: string;
}

export type LaunchContext =
  | { placement: 'header' }
  | { placement: 'section' }
  | { placement: 'row'; target: LaunchTarget }
  | { placement: 'selection'; assetIds: readonly string[] };

/** The `input` value posted to `POST /pipelines/{workflowId}/executions`. */
export interface WorkflowLaunchInput {
  source: typeof LAUNCH_SOURCE;
  slotId: string;
  placement: 'header' | 'section' | 'row' | 'selection';
  entity: { entityId: string; entityTypeId: string | null };
  view: { scope: string | null; version: number | null };
  sectionId?: string;
  target?: LaunchTarget;
  assetIds?: string[];
}

export interface BuildLaunchInputArgs {
  slot: ContextSummaryActionSlot;
  entityId: string;
  summary: ContextSummary | undefined;
  context: LaunchContext;
}

/**
 * Strip the optional edge keys a row did not carry.
 *
 * Omitted rather than sent as `undefined`, because `JSON.stringify` drops `undefined`
 * silently and a pipeline reading `"relationshipId" in target` would then get a different
 * answer before and after serialization. Building the object without the key means the
 * in-memory value and the wire value agree, which is what the payload test asserts.
 */
function cleanTarget(target: LaunchTarget): LaunchTarget {
  const out: LaunchTarget = { kind: target.kind, id: target.id };
  if (target.relationshipId) out.relationshipId = target.relationshipId;
  if (target.relationshipType) out.relationshipType = target.relationshipType;
  return out;
}

/**
 * Build the payload for one launch.
 *
 * `entityId` comes from the ROUTE, not from `summary.entityId`: the summary is a fetch
 * that can be stale or absent, and the entity the reader is looking at is the one the
 * route resolved. The echo's `{scope, version}` DOES come from the summary, and must —
 * it records which definition placed the slot, so a run can be attributed to the version
 * that offered it. When the summary has not arrived the echo is explicitly null rather
 * than omitted: "we do not know which version" is a fact worth recording, and the
 * contract admits nulls there for the fallback rung anyway.
 *
 * `sectionId` is taken from the SLOT rather than from the caller. The server withholds a
 * slot whose section does not resolve, so the slot's own value is the one the offer was
 * made about; letting a call site pass its own would allow a section's toolbar to launch
 * a slot belonging to a different section.
 */
export function buildLaunchInput({
  slot,
  entityId,
  summary,
  context,
}: BuildLaunchInputArgs): WorkflowLaunchInput {
  const input: WorkflowLaunchInput = {
    source: LAUNCH_SOURCE,
    slotId: slot.slotId,
    placement: context.placement,
    entity: {
      entityId,
      entityTypeId: summary?.entityType ?? null,
    },
    view: {
      scope: summary?.view?.scope ?? null,
      version: summary?.view?.version ?? null,
    },
  };

  if (context.placement === 'header') return input;

  // Every remaining placement is section-bearing, and the server guarantees the slot
  // names a section that resolved. A slot that somehow lacks one omits the key and the
  // contract rejects the payload — which is the right failure: loud, at the boundary,
  // rather than a run attributed to no section.
  if (slot.sectionId) input.sectionId = slot.sectionId;

  if (context.placement === 'row') {
    input.target = cleanTarget(context.target);
  } else if (context.placement === 'selection') {
    input.assetIds = [...context.assetIds];
  }

  return input;
}

/**
 * The deep link to this execution on the status surface.
 *
 * `?executionId=` is the parameter `routes/_layout/workflows/executions.tsx` already
 * validates and uses to open a run's detail drawer on mount — the same deep-link the
 * dashboard widget rows use. Reusing it means the launch confirmation lands a reader
 * exactly where a run is already inspectable, instead of on a filtered list they have to
 * search.
 */
export function executionStatusHref(executionId: string): string {
  return `${EXECUTION_STATUS_ROUTE}?executionId=${encodeURIComponent(executionId)}`;
}

/**
 * The `row` target for a RELATIONSHIP table row.
 *
 * `kind: 'entity'` — a relationship row names a counterpart ENTITY, and the edge rides
 * along so a pipeline can tell WHICH link was clicked when the same counterpart is linked
 * twice under different relationship types.
 *
 * A TOMBSTONED counterpart still produces a target and the caller still offers the action.
 * That is deliberate: a tombstone means the entity was deleted from the read plane, and a
 * workflow acting on a dangling edge (cleaning it up, for instance) is a legitimate thing
 * for an author to bind. Hiding the action would decide for the author which rows are worth
 * acting on.
 */
export function relationshipRowTarget(row: {
  relationshipId: string;
  relationshipType: string;
  counterpart: { entityId: string };
}): LaunchTarget {
  return {
    kind: 'entity',
    id: row.counterpart.entityId,
    relationshipId: row.relationshipId,
    relationshipType: row.relationshipType,
  };
}

/** The `row` target for an ASSET table row — `kind: 'asset'`, plus the edge. */
export function assetRowTarget(row: {
  relationshipId: string;
  assetId: string;
  relationshipType: string;
}): LaunchTarget {
  return {
    kind: 'asset',
    id: row.assetId,
    relationshipId: row.relationshipId,
    relationshipType: row.relationshipType,
  };
}
