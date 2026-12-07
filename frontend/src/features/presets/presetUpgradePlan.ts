/**
 * Bulk preset-upgrade planning — the pure half.
 *
 * `PresetProvenanceChip` already answers "this instance is behind its preset, review?"
 * for the one node you happen to be looking at. That is the wrong granularity for the
 * person who publishes the preset: they have just released v2 of a preset used by
 * thirty pipelines and have no way to find, let alone re-point, the instances still on
 * v1. This module is the planner behind that operation; the dialog is the shell.
 *
 * Everything here is a pure function over API shapes, and that is deliberate. The risk
 * in a bulk upgrade is not the UI, it is the PAYLOAD: the pipelines API replaces a
 * pipeline's whole configuration on PATCH, and its request models are `extra="forbid"`,
 * so a field passed through wrongly either erases live data or 400s the request. That
 * is exactly what a test can pin, and cheaply.
 *
 * ## Three decisions worth knowing
 *
 * **Matching requires an exact `presetId` + `origin` pair.** A preset id is unique only
 * within an origin, so a tenant copy and the system preset it was copied from can share
 * one. Upgrading on a bare id match would re-point instances at a preset they were never
 * configured from. And where the pair still is not enough to prove the reference — an
 * imported pipeline naming a `tenant` preset, see `foreignCount` — the instance is
 * COUNTED and reported rather than silently skipped, because "nothing to upgrade" and
 * "I could not tell" are different answers.
 *
 * **The payload is built from an explicit allowlist**, not by spreading the record the
 * API returned. `NodeConfigRequest` forbids extra fields, so the payload has to be
 * exactly the declared set — and building it from a named list means a field added to
 * `NodeConfig` for the canvas's benefit cannot silently start 400-ing every upgrade.
 *
 * **An upgrade does NOT redeploy.** `PATCH /pipelines/{id}` bumps `current_version` and
 * writes a version snapshot; the running state machine is untouched until an explicit
 * deploy. That is the right split — a bulk write that silently redeployed thirty live
 * pipelines would be a much more dangerous button — but it means the UI has to say so,
 * or someone will believe the upgrade took effect in production.
 *
 * @module features/presets/presetUpgradePlan
 */

import type { NodeConfig, Pipeline, PipelineConfiguration } from '@/features/pipelines/types';
import { toPipelineSettingsRequest } from '@/features/pipelines/model/pipelineSettings';
import {
  applyPresetConfiguration,
  provenanceFromPreset,
  type NodePreset,
} from '@/features/workflow-canvas/api/presetTypes';

/** One node instance that is behind the preset's current state. */
export interface UpgradeInstance {
  instanceId: string;
  /** The instance's display alias — what the reader recognises in the canvas. */
  alias: string;
  /** The version or revision the instance recorded when the preset was applied. */
  recorded: string;
}

/** One pipeline with at least one stale instance. */
export interface UpgradePlanEntry {
  pipelineId: string;
  pipelineName: string;
  instances: UpgradeInstance[];
}

/** What a plan pass found, including what it could NOT decide. */
export interface UpgradePlan {
  entries: UpgradePlanEntry[];
  /** Total stale instances across every entry — what the confirm button counts. */
  instanceCount: number;
  /**
   * Instances already on the preset's current state. Reported so a plan with nothing
   * to do reads as "all 12 are current" rather than as an empty, possibly broken list.
   */
  currentCount: number;
  /**
   * Instances in an IMPORTED pipeline whose provenance names a `tenant`-origin preset.
   *
   * These are excluded, and the reason is a real hole in the wire format rather than
   * caution. A template's per-node provenance survives import verbatim — the templates
   * shaping code copies node dicts wholesale (`body_render.py::shape_for_destination`
   * keeps `nodes`/`edges`/`settings` and filters nothing inside a node) — but a preset
   * id is only unique within a tenant. So an imported node saying "configured from
   * `web-proxy`, origin `tenant`" resolves, in the IMPORTING tenant, to whatever their
   * own `web-proxy` happens to be: a different preset with the same id.
   *
   * At single-instance scale that is a wrong sentence on a chip. At bulk scale it would
   * be this dialog overwriting N nodes with the configuration of an unrelated preset,
   * which is the kind of mistake a plan must not be able to make. It is genuinely
   * UNVERIFIABLE rather than always wrong — re-importing your own template into your own
   * tenant is a legitimate case where the reference does resolve correctly — so the
   * answer is to report it and leave it alone, not to guess.
   *
   * Shared (`system`/`platform`) provenance is unaffected: those planes are cross-tenant
   * by construction, so the same id means the same preset everywhere.
   */
  foreignCount: number;
}

/** The label a plan row shows for the state the preset is moving TO. */
export function targetMarker(preset: NodePreset): string {
  return preset.origin === 'tenant'
    ? `rev ${preset.revision}`
    : `v${preset.latestVersion ?? preset.targetNodeVersion}`;
}

/** The label for what an instance recorded at apply time. */
function recordedMarker(node: NodeConfig, preset: NodePreset): string {
  return preset.origin === 'tenant'
    ? `rev ${node.sourcePresetRevision ?? 0}`
    : `v${node.sourcePresetVersion ?? '—'}`;
}

/**
 * Is this instance behind the preset?
 *
 * Mirrors `PresetProvenanceChip`'s per-instance rule exactly, and must keep doing so —
 * two different answers to "is this stale?" would mean the chip nudges for an instance
 * the bulk planner considers current, or the reverse.
 */
function isStale(node: NodeConfig, preset: NodePreset): boolean {
  if (preset.origin === 'tenant') {
    return preset.revision > (node.sourcePresetRevision ?? 0);
  }
  const latest = preset.latestVersion ?? '';
  return Boolean(latest) && latest !== (node.sourcePresetVersion ?? '');
}

/** Does this instance provably come from this preset? */
function matches(node: NodeConfig, preset: NodePreset): boolean {
  return node.sourcePresetId === preset.presetId && node.sourcePresetOrigin === preset.origin;
}

/**
 * Is a `tenant`-origin reference in this pipeline verifiable at all?
 *
 * A preset id is unique only within a tenant, and an imported pipeline's provenance was
 * written by whoever authored the template. So in an imported pipeline a `tenant`-origin
 * id may name the author's preset rather than the reader's, and the two are
 * indistinguishable from the id alone. Shared planes are exempt: `system`/`platform` ids
 * mean the same preset in every tenant.
 */
function isUnverifiableImport(node: NodeConfig, preset: NodePreset, pipeline: Pipeline): boolean {
  return (
    preset.origin === 'tenant' &&
    node.sourcePresetOrigin === 'tenant' &&
    node.sourcePresetId === preset.presetId &&
    Boolean(pipeline.sourceTemplateId)
  );
}

/**
 * Build the upgrade plan for a preset across a set of fully-read pipelines.
 *
 * Pipelines must carry their `configuration` — the LIST payload deliberately omits it,
 * so the caller has to have fetched details. A pipeline with no configuration
 * contributes nothing rather than being reported as current, since "we did not look"
 * must not read as "there is nothing there".
 */
export function planPresetUpgrade(pipelines: Pipeline[], preset: NodePreset): UpgradePlan {
  const entries: UpgradePlanEntry[] = [];
  let instanceCount = 0;
  let currentCount = 0;
  let foreignCount = 0;

  for (const pipeline of pipelines) {
    const nodes = pipeline.configuration?.nodes;
    if (!nodes) continue;

    const stale: UpgradeInstance[] = [];
    for (const node of nodes) {
      // Checked BEFORE staleness: an unverifiable reference must not be compared
      // against this preset's version at all, because the number it would be compared
      // with belongs to a different preset.
      if (isUnverifiableImport(node, preset, pipeline)) {
        foreignCount += 1;
        continue;
      }
      if (!matches(node, preset)) continue;
      if (!isStale(node, preset)) {
        currentCount += 1;
        continue;
      }
      stale.push({
        instanceId: node.instanceId,
        alias: node.alias,
        recorded: recordedMarker(node, preset),
      });
    }

    if (stale.length > 0) {
      entries.push({
        pipelineId: pipeline.pipelineId,
        pipelineName: pipeline.name,
        instances: stale,
      });
      instanceCount += stale.length;
    }
  }

  return { entries, instanceCount, currentCount, foreignCount };
}

/**
 * The exact node fields `NodeConfigRequest` accepts, rebuilt one at a time.
 *
 * NOT a spread of the stored node. The request models are `extra="forbid"`, so the payload
 * has to be exactly the declared set — and building it from a named list means a field
 * added to `NodeConfig` for the canvas's benefit cannot silently start 400-ing every
 * upgrade. The list below IS the contract; keep it in step with `NodeConfigRequest`.
 *
 * `retryPolicy` is forwarded even though the API discards it on every write path today
 * (`create_pipeline`, `update_pipeline` and `validate_pipeline` all hardcode
 * `retry_policy=None`, so nothing can set one). Forwarding costs one branch and means
 * this stops losing the field the moment that is fixed, rather than becoming a second
 * place to fix.
 */
function toRequestNode(node: NodeConfig): NodeConfig {
  const request: NodeConfig = {
    instanceId: node.instanceId,
    nodeType: node.nodeType,
    alias: node.alias,
    category: node.category,
    executionPattern: node.executionPattern,
    configuration: node.configuration ?? {},
  };
  // Optional fields are only emitted when present, so an upgraded payload stays as
  // close to the stored one as the contract allows.
  if (node.position !== undefined) request.position = node.position;
  if (node.version !== undefined) request.version = node.version;
  if (node.retryPolicy !== undefined) request.retryPolicy = node.retryPolicy;
  if (node.sourcePresetId !== undefined && node.sourcePresetId !== null) {
    request.sourcePresetId = node.sourcePresetId;
    request.sourcePresetVersion = node.sourcePresetVersion ?? undefined;
    request.sourcePresetRevision = node.sourcePresetRevision ?? undefined;
    request.sourcePresetOrigin = node.sourcePresetOrigin ?? undefined;
  }
  return request;
}

/**
 * Re-point one instance at the preset's current state.
 *
 * Uses the same `applyPresetConfiguration` the picker and the provenance chip use, so a
 * partial preset overlays and a complete one replaces — bulk and single-instance cannot
 * disagree about what "apply" means. Provenance is refreshed to the new version, which
 * is what stops the chip nudging about an upgrade that already happened.
 */
function upgradeNode(node: NodeConfig, preset: NodePreset): NodeConfig {
  const request = toRequestNode(node);
  const provenance = provenanceFromPreset(preset);
  return {
    ...request,
    configuration: applyPresetConfiguration(preset, request.configuration ?? {}),
    sourcePresetId: provenance.sourcePresetId,
    sourcePresetVersion: provenance.sourcePresetVersion ?? undefined,
    sourcePresetRevision: provenance.sourcePresetRevision ?? undefined,
    sourcePresetOrigin: provenance.sourcePresetOrigin,
  };
}

/**
 * The `configuration` to PATCH for one pipeline, with its stale instances upgraded.
 *
 * Every node is rebuilt through the allowlist, not only the upgraded ones: a PATCH
 * replaces the whole configuration, so an untouched node still has to survive the round
 * trip in a shape the request model accepts.
 */
export function buildUpgradedConfiguration(
  pipeline: Pipeline,
  preset: NodePreset
): PipelineConfiguration {
  const config = pipeline.configuration;
  const nodes = (config?.nodes ?? []).map((node) =>
    // The same three-part guard the plan uses, and it has to be the same or the payload
    // would rewrite a node the plan promised to leave alone — including an unverifiable
    // imported reference, which is the one case where "upgrade" means "overwrite with an
    // unrelated preset's configuration".
    matches(node, preset) && isStale(node, preset) && !isUnverifiableImport(node, preset, pipeline)
      ? upgradeNode(node, preset)
      : toRequestNode(node)
  );

  return {
    nodes,
    // Edges are forwarded as read: `EdgeConfigRequest` accepts exactly what the response
    // carries, and re-deriving them is how a Save silently demotes every primary edge
    // (see `EdgeConfig`). Settings are allowlisted: a GET also returns `identity`, which
    // the request model refuses (see `toPipelineSettingsRequest`).
    edges: config?.edges ?? [],
    settings: toPipelineSettingsRequest(config?.settings),
  };
}
