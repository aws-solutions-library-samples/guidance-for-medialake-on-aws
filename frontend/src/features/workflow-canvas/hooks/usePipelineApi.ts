/**
 * Pipeline API Hook
 *
 * Provides save, load, and deploy actions for pipeline canvas integration.
 * Uses the existing pipeline CRUD hooks from the pipelines feature.
 *
 * **Save** persists the canvas as a DRAFT (no infrastructure provisioned).
 * **Deploy** either:
 *   - Creates a new pipeline with `deploy: true` (first deploy), OR
 *   - Calls `POST /pipelines/{id}/deploy` (redeploy existing pipeline).
 *
 * The backend Deploy Lambda handles IAM role creation, per-node Lambda
 * provisioning, Step Functions state machine generation, and trigger
 * wiring — all asynchronously.
 */

import { useCallback } from 'react';
import type { Node as FlowNode } from '@xyflow/react';
import {
  useCreatePipeline,
  useDeployPipeline,
  usePipeline,
  useUpdatePipeline,
} from '@/features/pipelines/api';
import { useRestorePipelineVersion } from '@/features/pipelines/api/versions';
import type { PipelineRunAs } from '@/features/pipelines/types';
import { useWorkflowStore, normalizeDeploymentStatus } from '../store';
import { buildNodeConfig } from '../store/workflowStore';
import { carryHandles } from '../utils/nodeSpec';
import { useNodes } from '../api/nodeHooks';
import { recomputeDynamicOutputs } from '../utils/dynamicOutputs';
import { layoutOnOpen } from '../utils/autoLayout';
import { pipelineSaveRetryOptions } from './pipelineSaveRetry';
import {
  serializePipeline,
  deserializePipeline,
  type PipelineSettings,
} from '../services/pipelineSerializer';

/**
 * The settings an existing pipeline was loaded with, for a write that edits none.
 * `undefined` for a pipeline not yet created (the API applies its defaults).
 */
function persistedSettings(
  record: { configuration?: { settings?: Record<string, unknown> } } | null | undefined
): PipelineSettings | undefined {
  const settings = record?.configuration?.settings;
  return settings ? (settings as PipelineSettings) : undefined;
}

interface UsePipelineApiOptions {
  pipelineId?: string;
}

/**
 * Hook providing save/load/deploy pipeline actions
 * that bridge the canvas store with the Pipelines API.
 */
export function usePipelineApi(options: UsePipelineApiOptions = {}) {
  const { pipelineId } = options;

  const createPipeline = useCreatePipeline();
  // Saves retry once on a 409 PIPE_022 (a deploy finished while the PATCH was in
  // flight) and never on anything else — see pipelineSaveRetry.
  const updatePipeline = useUpdatePipeline(pipelineSaveRetryOptions);
  const deployMutation = useDeployPipeline();
  const restoreMutation = useRestorePipelineVersion(pipelineId);
  const { data: pipeline, isLoading, refetch: refetchPipeline } = usePipeline(pipelineId);
  // Node catalog — needed to re-derive each loaded node's display/handle config.
  const { data: nodeCatalog, isLoading: isCatalogLoading } = useNodes();

  /**
   * Save the canvas as a DRAFT — no infrastructure provisioned.
   * Creates a new pipeline if no pipelineId, otherwise updates existing.
   */
  const savePipeline = useCallback(
    async (
      metadata: {
        name: string;
        description?: string;
        teamId?: string | null;
        runAs?: PipelineRunAs | null;
      },
      settings?: PipelineSettings
    ) => {
      const state = useWorkflowStore.getState();
      // The canvas edits no settings, so an existing pipeline keeps its own: an
      // empty block would reset a template's concurrency, retries and timeout to
      // the API defaults on every Save.
      const payload = serializePipeline(
        state.nodes,
        state.edges,
        settings ?? persistedSettings(pipeline),
        metadata
      );

      if (pipelineId) {
        return updatePipeline.mutateAsync({
          id: pipelineId,
          data: {
            name: payload.name,
            description: payload.description,
            configuration: payload.configuration,
            // Team scope — presence-based on the wire:
            // only send teamId when the caller provided it (loadPipeline seeds
            // the canvas metadata from the record, so an unchanged save sends
            // the same value and the backend treats it as a no-op). `null`
            // explicitly clears back to tenant scope.
            ...(metadata.teamId !== undefined ? { teamId: metadata.teamId } : {}),
            // Run-as — presence-based like team scope: sent only once the canvas
            // has it from the record, so a save never clears it by omission. The
            // stored value sent back is a no-op; `null` clears it.
            ...(metadata.runAs !== undefined ? { runAs: metadata.runAs } : {}),
          },
        });
      }

      return createPipeline.mutateAsync({
        ...payload,
        ...(metadata.teamId ? { teamId: metadata.teamId } : {}),
      });
    },
    [pipelineId, pipeline, createPipeline, updatePipeline]
  );

  // Apply a pipeline record to the canvas store. Shared by loadPipeline (mount)
  // and discardChanges (revert) — the latter passes a freshly-refetched record
  // rather than the possibly-stale hook closure.
  const applyPipelineToCanvas = useCallback(
    (record: NonNullable<typeof pipeline>) => {
      if (!record?.configuration) return null;

      const { nodes, edges, settings } = deserializePipeline(record.configuration);

      // Re-derive each node's display/handle `config` from the node catalog. The
      // serializer drops this catalog schema on save (it's reconstructable), so a
      // loaded node has no `data.config` — and AINode throws on `config.fields`
      // without it. Looking the node up by `nodeId` rebuilds its inputs/outputs so
      // handles + edges render, exactly like a freshly dropped node.
      const summaryByNodeId = new Map((nodeCatalog ?? []).map((s) => [s.nodeId, s]));
      const enriched = nodes.map((node) => {
        if (node.data.config) return node;
        const nodeId = (node.data.nodeId as string | undefined) ?? (node.data.nodeType as string);
        const summary = summaryByNodeId.get(nodeId);
        const conns = summary?.connections;
        const config = buildNodeConfig({
          nodeId,
          version: (node.data.version as string | undefined) ?? summary?.latestVersion ?? '1.0.0',
          title: (node.data.label as string | undefined) ?? summary?.title ?? nodeId,
          category: (node.data.category as string | undefined) ?? summary?.category ?? 'flow',
          // Same carry as the palette drag (utils/nodeSpec): a loaded node must
          // read exactly like a dropped one, kinds, descriptions and output
          // fields included, or the hover cards and reference picker are empty
          // on every saved pipeline.
          inputs: carryHandles(conns?.inputs as never, false),
          outputs: carryHandles(conns?.outputs as never, true),
          dynamicOutputs: conns?.dynamic_outputs ?? conns?.dynamicOutputs,
        });

        // Nodes with dynamic outputs (e.g. conditional-branch) emit one output
        // handle per rule. The serializer doesn't persist the computed handles, so
        // recompute them from the saved field values — otherwise an edge targeting
        // a per-rule handle (e.g. sourceHandle "branch_proxy") has nothing to
        // attach to and react-flow silently drops it.
        const dynamicOutputs = config.dynamicOutputSpec?.enabled
          ? recomputeDynamicOutputs(
              config.dynamicOutputSpec,
              (node.data.fieldValues as Record<string, unknown> | undefined) ??
                (node.data.configuration as Record<string, unknown> | undefined) ??
                {}
            )
          : undefined;

        return { ...node, data: { ...node.data, config, dynamicOutputs } };
      });

      // Overlapping or stacked stored positions (most shipped templates) open
      // auto-organized; a clean, saved arrangement opens exactly as saved. This
      // runs BEFORE markSaved below, so the tidy layout is the loaded baseline,
      // not an edit: opening a pipeline never makes it dirty (see layoutOnOpen).
      // The deserialized StoreNode is a React Flow node at runtime (the same cast
      // handleAutoOrganize makes); positions are the only thing layout rewrites.
      const arranged = layoutOnOpen(enriched as unknown as FlowNode[], edges)
        .nodes as unknown as typeof enriched;

      const actions = useWorkflowStore.getState().actions;
      // StoreNode from deserializer is compatible with the store's WorkflowNode
      // at runtime — the store accepts the serialized shape via setNodes.
      actions.setNodes(arranged as Parameters<typeof actions.setNodes>[0]);
      actions.setEdges(edges);
      actions.setWorkflowName(record.name);
      // Seed the version badge + deployment status from the persisted record.
      // Without this an already-saved/deployed pipeline opens showing the store's
      // default "V1 / DRAFT" regardless of its real version and status. The live
      // deployment badge is additionally kept fresh by useDeploymentPolling; this
      // seeds the canvas store's own version metadata (VersionBadge source).
      actions.hydrateVersion(
        record.currentVersion ?? 1,
        normalizeDeploymentStatus(record.status),
        record.deployedVersion ?? null
      );
      // Team scope: seed the canvas metadata from the record
      // so the scope control reflects — and an unchanged save round-trips — the
      // persisted scope.
      actions.setWorkflowTeamId(record.teamId ?? null);
      // Run-as: seeded the same way, so the control shows it and an unchanged
      // save sends back exactly what is stored.
      actions.setWorkflowRunAs(record.runAs ?? null);
      // Loading is not an edit — capture the loaded graph as the saved baseline so
      // the canvas isn't immediately "dirty" (which would trip the unsaved-changes
      // guard on navigate-away even though the user hasn't touched anything).
      actions.markSaved();
      // Nor is it undoable: the undo stack belongs to THIS pipeline's edits, and
      // must not step back into whatever graph was on the canvas before.
      actions.clearHistory();

      return { nodes: arranged, edges, settings };
    },
    [nodeCatalog]
  );

  const loadPipeline = useCallback(() => {
    if (!pipeline) return null;
    return applyPipelineToCanvas(pipeline);
  }, [pipeline, applyPipelineToCanvas]);

  /**
   * Discard unsaved canvas edits, reverting to the last persisted config.
   *
   * Refetches `GET /pipelines/{id}` (bypassing any stale cache) and re-applies
   * it, so the canvas returns to what's saved/deployed. `applyPipelineToCanvas`
   * calls `markSaved()`, so the canvas is clean afterward. No-op for a new,
   * never-saved pipeline (nothing to revert to).
   *
   * TODO(undo/redo): a fuller model would offer undo/redo plus explicit
   * "revert to last deployed" vs "revert to last saved" — this reverts to the
   * persisted record, which for a freshly-deployed pipeline is the deployed
   * config.
   */
  const discardChanges = useCallback(async () => {
    if (!pipelineId) return null;
    const { data: fresh } = await refetchPipeline();
    if (!fresh) return null;
    return applyPipelineToCanvas(fresh);
  }, [pipelineId, refetchPipeline, applyPipelineToCanvas]);

  /**
   * Restore an earlier version, then load the restored pipeline onto the canvas
   * (clean: the restore is already saved). Returns the new version number.
   */
  const restoreVersion = useCallback(
    async (targetVersion: number) => {
      if (!pipelineId) return null;
      const result = await restoreMutation.mutateAsync(targetVersion);
      const { data: fresh } = await refetchPipeline();
      if (fresh) applyPipelineToCanvas(fresh);
      return result.newVersion;
    },
    [pipelineId, restoreMutation, refetchPipeline, applyPipelineToCanvas]
  );

  /**
   * Deploy the pipeline — provisions infrastructure asynchronously.
   *
   * For an existing pipeline (pipelineId is set):
   *   1. Save the latest canvas state (PATCH /pipelines/{id})
   *   2. Trigger deployment (POST /pipelines/{id}/deploy)
   *
   * For a new pipeline (no pipelineId):
   *   1. Create with `deploy: true` (POST /pipelines with deploy flag)
   *   2. Backend creates the pipeline AND async-invokes the Deploy Lambda
   */
  const deployPipeline = useCallback(
    async (
      metadata: {
        name: string;
        description?: string;
        teamId?: string | null;
        runAs?: PipelineRunAs | null;
      },
      settings?: PipelineSettings
    ) => {
      const state = useWorkflowStore.getState();
      // See savePipeline: an existing pipeline keeps its own settings.
      const payload = serializePipeline(
        state.nodes,
        state.edges,
        settings ?? persistedSettings(pipeline),
        metadata
      );

      if (pipelineId) {
        // Existing pipeline: save latest state, then trigger redeploy
        await updatePipeline.mutateAsync({
          id: pipelineId,
          data: {
            name: payload.name,
            description: payload.description,
            configuration: payload.configuration,
            // Team scope and run-as — see savePipeline.
            ...(metadata.teamId !== undefined ? { teamId: metadata.teamId } : {}),
            ...(metadata.runAs !== undefined ? { runAs: metadata.runAs } : {}),
          },
        });
        return deployMutation.mutateAsync(pipelineId);
      }

      // New pipeline: create with deploy flag
      return createPipeline.mutateAsync({
        ...payload,
        deploy: true,
        ...(metadata.teamId ? { teamId: metadata.teamId } : {}),
      });
    },
    [pipelineId, pipeline, createPipeline, updatePipeline, deployMutation]
  );

  return {
    savePipeline,
    loadPipeline,
    discardChanges,
    restoreVersion,
    isRestoring: restoreMutation.isPending,
    deployPipeline,
    pipeline,
    isLoading,
    isCatalogLoading,
    isSaving: createPipeline.isPending || updatePipeline.isPending,
    isDeploying: deployMutation.isPending,
  };
}
