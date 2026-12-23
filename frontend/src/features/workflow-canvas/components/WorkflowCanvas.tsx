import { useState, useCallback, useRef, useEffect, useMemo, type CSSProperties } from 'react';
import {
  ReactFlow,
  Background,
  MiniMap,
  type ReactFlowInstance,
  type Node,
  type Edge,
  type OnNodesChange,
  type OnEdgesChange,
  type OnConnect,
  type OnSelectionChangeFunc,
  type NodeMouseHandler,
  type OnConnectEnd,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import '../styles/workflow-canvas.css';
import { useNavigate } from '@tanstack/react-router';

import { AINode } from './AINode';
import { NodePalette } from './NodePalette';
import { NodePanel } from './node-panel/NodePanel';
import { WorkflowHeader } from './WorkflowHeader';
import { NodeUpdateAvailabilityProvider } from '../context/nodeUpdateAvailabilityContext';
import { RedeployBanner } from './RedeployBanner';
import { CanvasControls } from './CanvasControls';
import { VersionHistoryModal } from './VersionHistoryModal';
import { DeploymentConfirmModal } from './DeploymentConfirmModal';
import { TestPipelineDialog } from './TestPipelineDialog';
import { ExecutionOverlay } from './ExecutionOverlay';
import { PipelineRunsDock } from '@/features/pipelines';
import type { PipelineStateSelection } from '@/features/pipelines/components/PipelineStateBrowser';
import { PipelineStateDialog } from './PipelineStateDialog';
import { DeletableEdge } from './DeletableEdge';
import { NodeSettingsContext } from '../context/nodeSettingsContext';
import {
  CanvasExecutionContext,
  type CanvasExecutionContextValue,
} from '../context/canvasExecutionContext';
import { useExecutionTimeline } from '@/features/pipelines/api/executions';
import { useWorkflowCanvas, useDirtyGuard } from '../hooks';
import {
  useWorkflowMetadata,
  useWorkflowActions,
  useWorkflowStore,
  useDeploymentActions,
  useTestExecutionArn,
  useTestExecutionId,
  normalizeDeploymentStatus,
} from '../store';
import {
  findDisconnectedNodes,
  mapProcessorEdges,
  type ConnectivityEdge,
  type ConnectivityNode,
} from '../utils/graphConnectivity';
import { EDITOR_LAYOUT_OPTIONS, getLayoutedElements } from '../utils/autoLayout';
import { styleEdges, type StyleableNode } from '../utils/edgeStyling';
import { usePipelineApi } from '../hooks/usePipelineApi';
import {
  consumePendingCanvasChangeSet,
  hasPendingCanvasChangeSet,
} from '../agent/pendingChangeSet';
import { resolveChangeSetSpecs } from '../agent/resolveChangeSet';
import { useDeploymentPolling } from '../hooks/useDeploymentPolling';
import { useQueryClient } from '@tanstack/react-query';
import { useNodes } from '../api/nodeHooks';
import { useFrontendToolRegistry } from '@/features/chat/runtime/frontendToolRegistry';
import {
  applyCanvasEdits,
  deployCanvasTool,
  saveCanvasTool,
  summarizeCanvas,
} from '../agent/canvasAgentTools';
import { confirmToolAction } from '@/features/chat/runtime/toolConfirm';
import { toast, Spinner } from '@/shared/components/ui/primitives';
import { confirm } from '@/shared/components/feedback';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { ApiError } from '@/shared/api';
import { useLeftMenuSidebarWidth } from '@/features/layout';
import { useCanvasCommands } from '../hooks/useCanvasCommands';
import { useCanvasFitOptions } from '../hooks/useCanvasFitOptions';
import { useCanUndo, useCanRedo } from '../store';
import { explainConnection, type WorkflowNode } from '../utils/connectionValidator';
import { QuickAddPopover, type QuickAddAnchor } from './QuickAddPopover';
import { NodeContextMenu, type NodeContextMenuState } from './NodeContextMenu';
import { SaveBlockDialog } from './SaveBlockDialog';
import { BLOCK_DRAG_TYPE } from './BlocksSection';
import { blockKeys, type Block } from '../api/blockHooks';
import { placeBlock } from '../utils/blocks';
import { planBlockWiring, type BlockNeed } from '../utils/blockWiring';
import { BlockWiringPrompt } from './BlockWiringPrompt';
import { describeSaveFailure, problemLines } from '../utils/saveFailure';

/** One line for the assistant: the problems the server named, or its summary. */
function saveFailureText(error: unknown): string {
  const failure = describeSaveFailure(error);
  if (failure.problems.length > 0) {
    return failure.problems.map((p) => `${p.code}: ${p.message}`).join('; ');
  }
  return failure.fallbackMessage ?? String(error);
}
import {
  clearIssuesOnChange,
  getSaveIssuesActions,
  type SaveIssue,
} from '../store/saveIssuesStore';
import type { WorkflowNode as ValidatorNode } from '../utils/connectionValidator';
import { BlockGroupNode, BlockLabelNode, BlockProxyNode } from './BlockNodes';
import { useBlockView } from '../hooks/useBlockView';
import {
  BLOCK_GROUP_TYPE,
  BLOCK_LABEL_TYPE,
  BLOCK_PROXY_TYPE,
  isProxyEdgeId,
} from '../utils/blockGrouping';
import type { NodeSummary } from '../api/nodeTypes';
import { recordRecentNode, toAddNodeSpec } from '../utils/nodeSpec';
import type { NodeData } from '../types';

/**
 * Team-scope membership rejection: the backend responds
 * 400 with PIPE_TEAM_001/002 embedded in the message when the caller isn't a
 * member of the selected (or current owning) team. Best-effort detection so
 * the toast explains the fix instead of a generic save failure.
 */
function isTeamScopeMembershipError(error: unknown): boolean {
  if (!ApiError.isApiError(error) || error.status !== 400) return false;
  const haystack = `${error.message} ${JSON.stringify(error.details ?? '')}`;
  return haystack.includes('PIPE_TEAM');
}

const nodeTypes = {
  aiNode: AINode,
  [BLOCK_GROUP_TYPE]: BlockGroupNode,
  [BLOCK_LABEL_TYPE]: BlockLabelNode,
  [BLOCK_PROXY_TYPE]: BlockProxyNode,
};

const edgeTypes = {
  default: DeletableEdge,
};

export interface WorkflowCanvasProps {
  pipelineId?: string;
  /**
   * Catalog node ID to pre-place on a blank canvas (create mode only).
   * Set via the `?addNode=` search param — e.g. the AI assistant hands off
   * "build a workflow with a connector trigger" as `?addNode=connector-ingest-trigger`.
   */
  prefillNodeId?: string;
  /** Open the State dialog at this document (a step's "Open in State" deep link). */
  initialStateSelection?: PipelineStateSelection;
}

export const WorkflowCanvas = ({
  pipelineId,
  prefillNodeId,
  initialStateSelection,
}: WorkflowCanvasProps) => {
  const reactFlowWrapper = useRef<HTMLDivElement>(null);
  const [reactFlowInstance, setReactFlowInstance] = useState<ReactFlowInstance | null>(null);

  // Default the palette closed — it now lives on the right next to the
  // node-settings / version-history drawers, so starting collapsed keeps
  // the canvas maximally visible until the user needs to drag a node.
  const [isPaletteOpen, setIsPaletteOpen] = useState(false);
  // Canvas lock — disables node drag/connect/select/pan/zoom when true.
  const [isCanvasLocked, setIsCanvasLocked] = useState(false);
  const [selectedNodeForSettings, setSelectedNodeForSettings] = useState<{
    instanceId: string;
    nodeId: string;
    version: string;
  } | null>(null);
  const [isVersionHistoryOpen, setIsVersionHistoryOpen] = useState(false);
  const [isRunsDockOpen, setIsRunsDockOpen] = useState(false);
  // Pipeline state.
  const [isStateOpen, setIsStateOpen] = useState(!!initialStateSelection);
  const [isDeployModalOpen, setIsDeployModalOpen] = useState(false);
  // Draft-test dialog + live execution overlay.
  const [isTestDialogOpen, setIsTestDialogOpen] = useState(false);
  const testExecutionArn = useTestExecutionArn(pipelineId ?? '');
  const testExecutionId = useTestExecutionId(pipelineId ?? '');
  const { setTestExecutionArn, setTestExecutionId } = useDeploymentActions();

  const { t } = useI18n('workflows');

  // A node's reported save problem disappears as soon as that node is edited or
  // reconnected; everything left is cleared on leaving the canvas.
  useEffect(() => {
    const stop = clearIssuesOnChange(
      (listener) =>
        useWorkflowStore.subscribe((state) =>
          listener(state as unknown as Parameters<typeof listener>[0])
        ),
      useWorkflowStore.getState() as unknown as Parameters<typeof clearIssuesOnChange>[1]
    );
    return () => {
      stop();
      getSaveIssuesActions().clear();
    };
  }, []);

  // Why a save (or the save before a test, or a deploy) failed — shown, not just
  // logged. A validation refusal becomes a toast naming the problems by node
  // LABEL, a ring on each node involved, and a "Show" action that frames them.
  const reportSaveFailure = useCallback(
    (error: unknown, fallbackKey: string) => {
      if (isTeamScopeMembershipError(error)) {
        toast.error(t('PIPELINES.SCOPE.MEMBERSHIP_ERROR'));
        return;
      }
      const failure = describeSaveFailure(error);
      if (!failure.isValidation) {
        getSaveIssuesActions().clear();
        toast.error(
          t(fallbackKey),
          failure.fallbackMessage ? { description: failure.fallbackMessage } : undefined
        );
        return;
      }
      const nodes = useWorkflowStore.getState().nodes;
      const labelFor = (id: string) =>
        nodes.find((n) => n.id === id)?.data.label as string | undefined;
      const lines = problemLines(failure, labelFor, t);
      const byNode: Record<string, SaveIssue[]> = {};
      failure.problems.forEach((pr) => {
        if (pr.instanceId) {
          // `??=` keeps the React Compiler from optimizing the whole component.
          const list = byNode[pr.instanceId] ?? (byNode[pr.instanceId] = []);
          list.push({
            code: pr.code,
            message: pr.message,
            field: pr.field,
            fieldScope: pr.fieldScope,
            params: pr.params,
          });
        }
      });
      getSaveIssuesActions().report(byNode);
      const shown = lines.slice(0, 3);
      const rest = lines.length - shown.length;
      toast.error(t('CANVAS.SAVE_BLOCKED', { count: lines.length }), {
        persistent: true,
        description: (
          <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs">
            {shown.map((line) => (
              <li key={line}>{line}</li>
            ))}
            {rest > 0 && (
              <li className="list-none text-text-secondary">
                {t('CANVAS.SAVE_BLOCKED_MORE', { count: rest })}
              </li>
            )}
          </ul>
        ),
        action:
          failure.nodeIds.length > 0 && reactFlowInstance
            ? {
                label: t('CANVAS.SAVE_BLOCKED_SHOW'),
                onClick: () => {
                  void reactFlowInstance.fitView({
                    nodes: failure.nodeIds.map((id) => ({ id })),
                    padding: 0.4,
                    duration: 400,
                  });
                },
              }
            : undefined,
      });
    },
    [t, reactFlowInstance]
  );
  const navigate = useNavigate();
  // Live width of the primary nav rail. The canvas chrome (back button, header,
  // minimap) is positioned with `--wf-nav-offset` so it clears the rail; the
  // rail width is dynamic (it widens when a nav lane opens), so a hardcoded
  // offset let the sidebar overlap — and intercept clicks on — the back button.
  const sidebarWidth = useLeftMenuSidebarWidth();
  const fitViewOptions = useCanvasFitOptions();
  useDirtyGuard();
  const metadata = useWorkflowMetadata();
  const { addNode, resetWorkflow, applyChangeSet } = useWorkflowActions();
  const pipelineApi = usePipelineApi({ pipelineId });

  // Poll deployment status when a pipeline is being deployed.
  // The hook auto-stops when status reaches a terminal state (DEPLOYED, FAILED, etc.).
  useDeploymentPolling(pipelineId ?? '', { enabled: !!pipelineId });

  // Reset canvas for a fresh pipeline on mount (no pipelineId = new pipeline)
  const hasReset = useRef(false);
  useEffect(() => {
    if (!hasReset.current && !pipelineId) {
      hasReset.current = true;
      resetWorkflow();
    }
  }, [resetWorkflow, pipelineId]);

  // Pre-place a catalog node on a blank canvas (create mode + ?addNode= param).
  // Waits for the node catalog so the spec carries real version + connections —
  // the same data the palette drag payload would include.
  const { data: catalogNodes } = useNodes();
  const queryClient = useQueryClient();
  const hasPrefilled = useRef(false);
  useEffect(() => {
    if (
      !prefillNodeId ||
      pipelineId ||
      hasPrefilled.current ||
      !hasReset.current ||
      !catalogNodes
    ) {
      return;
    }
    hasPrefilled.current = true;

    const node = catalogNodes.find((n) => n.nodeId === prefillNodeId);
    if (!node) {
      logger.warn('[WorkflowCanvas] Prefill node not found in catalog', { prefillNodeId });
      return;
    }

    addNode(
      // One spec builder for every way a node reaches the canvas (utils/nodeSpec),
      // so a trigger dropped by this button carries the same handle contract as
      // one dragged from the palette.
      toAddNodeSpec(node),
      // Left-of-center starting position — triggers are the head of a pipeline.
      { x: 120, y: 200 }
    );
    logger.info('[WorkflowCanvas] Prefilled node from search param', {
      nodeId: node.nodeId,
      version: node.latestVersion,
    });
  }, [prefillNodeId, pipelineId, catalogNodes, addNode]);

  // Let the assistant read and edit this canvas while it is open (frontend tools).
  // Registered only once the catalog is loaded: an edit needs it to build nodes and
  // settle ports. Unregistered on unmount, so a chat elsewhere offers no canvas tools.
  useEffect(() => {
    if (!catalogNodes) return;
    const ctx = { pipelineId: pipelineId ?? null, catalog: catalogNodes as never };
    return useFrontendToolRegistry.getState().register({
      canvas_get_pipeline: async () => summarizeCanvas(ctx),
      canvas_apply_edits: async (args) => applyCanvasEdits(ctx, args),
    });
  }, [catalogNodes, pipelineId]);

  // Apply a change set the agent proposed and the user approved in chat.
  //
  // Gated on `hasReset.current` and the catalog for the same two reasons as the
  // prefill above: resetWorkflow() would otherwise wipe what was just built, and a
  // spec without catalog data yields nodes with no handles for edges to attach to.
  // This is why the change set is applied HERE rather than where Apply was clicked
  // — the chat panel cannot know when this page has finished resetting.
  const hasAppliedChangeSet = useRef(false);
  useEffect(() => {
    if (pipelineId || hasAppliedChangeSet.current || !hasReset.current || !catalogNodes) return;
    if (!hasPendingCanvasChangeSet()) return;
    hasAppliedChangeSet.current = true;

    const proposed = consumePendingCanvasChangeSet();
    if (!proposed) return;

    const { changeSet, unknownNodeIds, unresolvedConnections } = resolveChangeSetSpecs(
      proposed,
      catalogNodes
    );
    if (unknownNodeIds.length > 0) {
      // Named but not in the catalog. Reported rather than substituted: a pipeline
      // missing a node is visibly incomplete, whereas one quietly rewired around
      // the gap looks finished and is wrong.
      logger.warn('[WorkflowCanvas] Change set named nodes the catalog does not have', {
        unknownNodeIds,
      });
      toast.error(t('CANVAS.AGENT.UNKNOWN_NODES', { nodes: unknownNodeIds.join(', ') }));
    }
    if ((changeSet.addNodes ?? []).length === 0) return;

    const result = applyChangeSet(changeSet);
    logger.info('[WorkflowCanvas] Applied agent change set', {
      nodesAdded: changeSet.addNodes?.length ?? 0,
      result,
    });

    // Every way an edge can go missing, said out loud.
    //
    // All of this used to be a single logger.info: nodes appeared, connections did
    // not, and nothing anywhere told the user or left a trace they could report.
    // A change set that loses its wiring is the failure mode of this whole feature,
    // so it is worth three toasts rather than a silent partial success.
    if (unresolvedConnections.length > 0) {
      const pairs = unresolvedConnections.map((c) => `${c.from} → ${c.to}`).join(', ');
      logger.warn('[WorkflowCanvas] Change set connections had undeterminable handles', {
        unresolvedConnections,
      });
      toast.warning(
        t('CANVAS.AGENT.UNRESOLVED_CONNECTIONS', {
          count: unresolvedConnections.length,
          pairs,
        })
      );
    }
    if (result.edgesRejected > 0) {
      logger.warn('[WorkflowCanvas] Change set connections were rejected on apply', {
        edgesRejected: result.edgesRejected,
        edgesAdded: result.edgesAdded,
      });
      toast.warning(t('CANVAS.AGENT.EDGES_REJECTED', { count: result.edgesRejected }));
    }
    // Nodes with nothing between them is not a pipeline. The proposal card counts
    // only nodes, so without this the user approves what looks complete and lands
    // on a canvas of islands with no explanation.
    if (result.nodesAdded > 1 && result.edgesAdded === 0 && unresolvedConnections.length === 0) {
      logger.warn('[WorkflowCanvas] Change set proposed no connections at all', {
        nodesAdded: result.nodesAdded,
      });
      toast.warning(t('CANVAS.AGENT.NO_CONNECTIONS', { count: result.nodesAdded }));
    }
  }, [pipelineId, catalogNodes, applyChangeSet, t]);

  // Load pipeline data on mount when editing an existing pipeline
  const hasLoaded = useRef(false);
  useEffect(() => {
    // Wait for the node catalog too — loadPipeline re-derives each node's
    // handle/display config from it; loading before it's ready yields nodes
    // with no handles (and edges that can't attach).
    if (
      pipelineId &&
      !pipelineApi.isLoading &&
      !pipelineApi.isCatalogLoading &&
      pipelineApi.pipeline &&
      !hasLoaded.current
    ) {
      hasLoaded.current = true;
      pipelineApi.loadPipeline();
      logger.info('[WorkflowCanvas] Pipeline loaded', { pipelineId });
    }
  }, [pipelineId, pipelineApi]);

  // The payload shared by save, test and deploy. Team scope:
  // null clears to tenant scope.
  const savePayload = useMemo(
    () => ({
      name: metadata.name || 'untitled-workflow',
      description: metadata.description,
      teamId: metadata.teamId ?? null,
      // Run-as: undefined until the record is loaded, so nothing is sent then.
      runAs: metadata.runAs,
    }),
    [metadata.name, metadata.description, metadata.teamId, metadata.runAs]
  );
  const handleSave = useCallback(async () => {
    // Pre-save graph validation (NF1): give specific, actionable feedback
    // instead of a silent no-op / generic failure on an incomplete graph.
    const { nodes: graphNodes, edges: graphEdges } = useWorkflowStore.getState();
    if (graphNodes.length === 0) {
      toast.error(t('CANVAS.VALIDATION.EMPTY'));
      return { ok: false as const, error: t('CANVAS.VALIDATION.EMPTY') };
    }
    if (graphNodes.length > 1) {
      // The map-items processor exemption lives in the shared rule — see
      // utils/graphConnectivity.
      const orphans = findDisconnectedNodes(
        graphNodes as unknown as ConnectivityNode[],
        graphEdges as unknown as ConnectivityEdge[]
      );
      if (orphans.length > 0) {
        toast.error(t('CANVAS.VALIDATION.DISCONNECTED', { count: orphans.length }));
        return {
          ok: false as const,
          error: t('CANVAS.VALIDATION.DISCONNECTED', { count: orphans.length }),
        };
      }
    }

    // Only the awaited call sits in the try: the React Compiler cannot optimize
    // a component whose try block contains `||` / `??` / `?.` expressions.
    let result: Awaited<ReturnType<typeof pipelineApi.savePipeline>>;
    try {
      result = await pipelineApi.savePipeline(savePayload);
    } catch (error) {
      // Team-scope membership rejection (400 PIPE_TEAM_001/002) gets a
      // specific, actionable message; everything else keeps the generic one.
      reportSaveFailure(error, 'CANVAS.SAVE_ERROR');
      logger.error('[WorkflowCanvas] Save failed', { error });
      return { ok: false as const, error: saveFailureText(error) };
    }

    // Mark canvas as clean after successful save
    useWorkflowStore.getState().actions.markSaved();
    getSaveIssuesActions().clear();

    // Refresh the version badge from the save result: config-changing saves
    // bump current_version server-side, so without this the badge stays stuck
    // at its loaded value (e.g. "V1") until a full reload.
    if (typeof result?.currentVersion === 'number') {
      useWorkflowStore
        .getState()
        .actions.hydrateVersion(
          result.currentVersion,
          normalizeDeploymentStatus(result.status),
          result.deployedVersion ?? null
        );
    }

    toast.success(t('CANVAS.SAVE_SUCCESS'));
    logger.info('[WorkflowCanvas] Pipeline saved', { id: result?.pipelineId });

    // For new pipelines, navigate to the edit route
    if (result?.pipelineId) {
      navigate({
        to: '/workflows/canvas/$pipelineId',
        params: { pipelineId: result.pipelineId },
      } as never);
    }
    return { ok: true as const, pipelineId: result?.pipelineId ?? pipelineId };
  }, [pipelineApi, savePayload, navigate, t, reportSaveFailure, pipelineId]);

  // Discard unsaved canvas edits, reverting to the last persisted config.
  const handleDiscard = useCallback(async () => {
    if (!pipelineId) return;
    const ok = await confirm({
      title: t('DIRTY_GUARD.TITLE'),
      message: t('CANVAS.DISCARD_CONFIRM'),
      confirmLabel: t('DIRTY_GUARD.LEAVE'),
      cancelLabel: t('DIRTY_GUARD.STAY'),
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await pipelineApi.discardChanges();
      toast.success(t('CANVAS.DISCARD_SUCCESS'));
      logger.info('[WorkflowCanvas] Changes discarded', { pipelineId });
    } catch (error) {
      toast.error(t('CANVAS.DISCARD_ERROR'));
      logger.error('[WorkflowCanvas] Discard failed', { error });
    }
  }, [pipelineApi, pipelineId, t]);

  // Restore an earlier version: the server writes it back as a new version and
  // the canvas reloads it. Unsaved canvas edits would be replaced, so the confirm says so.
  const handleRestoreVersion = useCallback(
    async (version: number) => {
      if (!pipelineId) return;
      const state = useWorkflowStore.getState();
      const next = state.metadata.currentVersion.version + 1;
      const ok = await confirm({
        title: t('VERSIONS.RESTORE_TITLE', { version }),
        message: t(state.isDirty ? 'VERSIONS.RESTORE_MESSAGE_DIRTY' : 'VERSIONS.RESTORE_MESSAGE', {
          version,
          next,
        }),
        confirmLabel: t('VERSIONS.RESTORE_BUTTON'),
        tone: state.isDirty ? 'danger' : 'default',
      });
      if (!ok) return;
      try {
        const created = await pipelineApi.restoreVersion(version);
        toast.success(t('VERSIONS.RESTORE_SUCCESS', { version, next: created ?? next }));
        logger.info('[WorkflowCanvas] Version restored', { pipelineId, version, created });
        setIsVersionHistoryOpen(false);
      } catch (error) {
        toast.error(t('VERSIONS.RESTORE_ERROR', { version }));
        logger.error('[WorkflowCanvas] Restore failed', { pipelineId, version, error });
      }
    },
    [pipelineApi, pipelineId, t]
  );

  // Auto-organize (F: shared Dagre layout): reflow the authored graph into a
  // clean, non-overlapping left-to-right layout and mark the canvas dirty so
  // the tidied positions persist on the next Save. Reversible via Discard.
  // Reads/writes the store directly (same pattern as handleSave) so it always
  // acts on the authoritative graph, not a render-time copy.
  const handleAutoOrganize = useCallback(() => {
    const { nodes: graphNodes, edges: graphEdges, actions } = useWorkflowStore.getState();
    if (graphNodes.length < 2) return;
    actions.checkpoint();
    const { nodes: layouted } = getLayoutedElements(
      graphNodes as unknown as Node[],
      graphEdges,
      EDITOR_LAYOUT_OPTIONS
    );
    actions.setNodes(layouted as never);
    toast.success(t('CANVAS.AUTO_ORGANIZE_SUCCESS'));
    logger.info('[WorkflowCanvas] Auto-organized canvas', { nodeCount: layouted.length });
  }, [t]);

  const {
    nodes,
    edges,
    onNodesChange,
    onNodeDragStart,
    onEdgesChange,
    onConnect,
    onDragOver,
    onSelectionChange,
    isValidConnection,
  } = useWorkflowCanvas();

  // Blocks are a VIEW over the store: group boxes behind expanded blocks, one
  // proxy in place of a collapsed one. React Flow renders the view; every event
  // it reports is translated back into store terms before it reaches the store.
  // Delete / ungroup a whole block. Each is one store mutation, so one undo.
  // Hidden on a locked canvas, like every other edit.
  // No toast of its own: removing nodes already raises the canvas's
  // "Deleted N nodes — Undo" toast, which carries a working Undo button.
  const deleteBlock = useCallback((blockInstanceId: string) => {
    useWorkflowStore.getState().actions.removeBlock(blockInstanceId);
  }, []);
  const ungroupBlock = useCallback(
    (blockInstanceId: string) => {
      useWorkflowStore.getState().actions.ungroupBlock(blockInstanceId);
      toast.success(t('BLOCKS.UNGROUPED'));
    },
    [t]
  );
  const blockView = useBlockView(
    nodes as Node[],
    edges,
    isCanvasLocked ? {} : { onDelete: deleteBlock, onUngroup: ungroupBlock }
  );
  const onNodesChangeViaBlocks = useCallback(
    (changes: Parameters<OnNodesChange>[0]) =>
      (onNodesChange as OnNodesChange)(blockView.translateNodeChanges(changes)),
    [onNodesChange, blockView]
  );
  const onEdgesChangeViaBlocks = useCallback(
    (changes: Parameters<OnEdgesChange>[0]) =>
      (onEdgesChange as OnEdgesChange)(
        changes.map((c) =>
          'id' in c && isProxyEdgeId(c.id) ? { ...c, id: blockView.realEdgeId(c.id) } : c
        )
      ),
    [onEdgesChange, blockView]
  );
  const onConnectViaBlocks = useCallback(
    (c: Parameters<OnConnect>[0]) => (onConnect as OnConnect)(blockView.translateConnection(c)),
    [onConnect, blockView]
  );

  // The Needs of the block just dropped, and where to show the prompt.
  // Declared before onDrop so the compiler sees the setter in declaration order.
  const [wiring, setWiring] = useState<{
    blockName: string;
    needs: BlockNeed[];
    at: { x: number; y: number };
  } | null>(null);
  const onDrop = useCallback(
    (event: React.DragEvent) => {
      event.preventDefault();

      if (!reactFlowInstance) return;

      // A block drop places a whole subgraph — re-aliased so it reads from itself,
      // every member carrying the block's provenance. The block body comes from
      // the query cache the palette already filled; a miss means the palette was
      // not the drag source, which is not a case worth a fetch.
      const blockRaw = event.dataTransfer.getData(BLOCK_DRAG_TYPE);
      if (blockRaw) {
        let blockId: string | undefined;
        try {
          blockId = (JSON.parse(blockRaw) as { blockId?: string }).blockId;
        } catch {
          blockId = undefined;
        }
        const cached = queryClient.getQueriesData<Block[]>({ queryKey: blockKeys.lists() });
        const block = cached.flatMap(([, list]) => list ?? []).find((b) => b.blockId === blockId);
        if (!block) {
          logger.error('[WorkflowCanvas] Block drop with no cached block', { blockId });
          return;
        }
        const at = reactFlowInstance.screenToFlowPosition({ x: event.clientX, y: event.clientY });
        const { nodes: existing, actions } = useWorkflowStore.getState();
        const placed = placeBlock(block, {
          at,
          catalog: catalogNodes ?? [],
          existing: existing as unknown as ValidatorNode[],
        });
        actions.addSubgraph(
          placed.nodes as unknown as Parameters<typeof actions.addSubgraph>[0],
          placed.edges
        );
        // Ask for the connections the block needs, rather than leaving the user to
        // find out at save. Skipped silently when there is nothing to ask.
        const after = useWorkflowStore.getState();
        const needs = planBlockWiring(
          placed.blockInstanceId,
          after.nodes as unknown as Parameters<typeof planBlockWiring>[1],
          after.edges
        );
        if (needs.length > 0) {
          setWiring({
            blockName: block.name,
            needs,
            at: { x: event.clientX + 16, y: event.clientY },
          });
        } else {
          toast.success(t('BLOCKS.PLACED', { name: block.name, count: placed.nodes.length }));
        }
        return;
      }

      const raw = event.dataTransfer.getData('application/reactflow');
      if (!raw) return;

      let spec: { nodeId: string; version: string; title: string; category: string };
      try {
        spec = JSON.parse(raw);
      } catch (error) {
        logger.error('[WorkflowCanvas] Invalid drag payload', { raw, error });
        return;
      }

      if (!spec.nodeId || !spec.version) {
        logger.error('[WorkflowCanvas] Drag payload missing nodeId/version', { spec });
        return;
      }

      const position = reactFlowInstance.screenToFlowPosition({
        x: event.clientX,
        y: event.clientY,
      });

      addNode(spec, position);
    },
    [reactFlowInstance, addNode, queryClient, catalogNodes, t]
  );

  const openNodeSettings = useCallback(
    (target: { instanceId: string; nodeId: string; version: string }) => {
      // A center modal does not compete with the right-docked palette, so the
      // palette's open state is left exactly as the user had it.
      setSelectedNodeForSettings(target);
    },
    []
  );

  const onNodeDoubleClick: NodeMouseHandler = useCallback(
    (_event, node) => {
      const data = node.data as NodeData | undefined;
      if (!data?.nodeId) {
        logger.error('[WorkflowCanvas] Node missing nodeId — cannot open settings', {
          rfId: node.id,
          data,
        });
        return;
      }
      // An unpinned `version` is tolerated — the modal resolves the node's
      // latest (pipelines saved before as-ran version pinning).
      openNodeSettings({ instanceId: node.id, nodeId: data.nodeId, version: data.version ?? '' });
    },
    [openNodeSettings]
  );

  const nodeSettingsContextValue = useMemo(() => ({ openNodeSettings }), [openNodeSettings]);

  /** Open settings by instance id alone — the hotkey/context-menu entry point. */
  const openSettingsById = useCallback(
    (instanceId: string) => {
      const node = useWorkflowStore.getState().nodes.find((n) => n.id === instanceId);
      const data = node?.data as NodeData | undefined;
      if (!data?.nodeId) return;
      openNodeSettings({ instanceId, nodeId: data.nodeId, version: data.version ?? '' });
    },
    [openNodeSettings]
  );

  // Editing commands + keyboard map (undo/redo, copy/paste/duplicate, nudge,
  // select-all, Enter → settings, / → palette search). One definition shared
  // with the toolbar and the node context menu.
  const commands = useCanvasCommands({
    openSettings: openSettingsById,
    bindKeyboard: true,
    disabled: isCanvasLocked,
    tidy: handleAutoOrganize,
  });
  const canUndo = useCanUndo();
  const canRedo = useCanRedo();

  // Quick-add: a connection dropped on the empty pane offers the nodes that
  // could accept it, at the drop point.
  const [quickAdd, setQuickAdd] = useState<QuickAddAnchor | null>(null);

  // Right-click on a node: the same commands as the hotkeys, discoverable.
  const [contextMenu, setContextMenu] = useState<NodeContextMenuState | null>(null);
  // "Save as block" — the selection at the moment the menu was opened. Captured
  // then, not when the dialog submits, because closing the menu clears the
  // React Flow selection.
  const [saveBlockIds, setSaveBlockIds] = useState<string[] | null>(null);
  const onNodeContextMenu: NodeMouseHandler = useCallback((event, node) => {
    event.preventDefault();
    // A block's group box has nothing to act on; its proxy stands for the block.
    if (node.type === BLOCK_GROUP_TYPE || node.type === BLOCK_LABEL_TYPE) return;
    const blockInstanceId =
      node.type === BLOCK_PROXY_TYPE
        ? (node.data.blockInstanceId as string)
        : (node.data?.blockInstanceId as string | undefined);
    setContextMenu({
      instanceId: node.id,
      x: event.clientX,
      y: event.clientY,
      blockInstanceId,
      isBlockProxy: node.type === BLOCK_PROXY_TYPE,
    });
  }, []);
  const copyInstanceId = useCallback(
    (id: string) => {
      void navigator.clipboard
        ?.writeText(id)
        .then(() => toast.success(t('CANVAS.INSTANCE_ID_COPIED')));
    },
    [t]
  );

  /**
   * A connection drag ended. Two outcomes the silent path used to swallow:
   *  - on a handle but rejected → say why (self / type / capacity)
   *  - on empty canvas → offer compatible next nodes (quick-add)
   */
  const onConnectEnd: OnConnectEnd = useCallback(
    (event, state) => {
      if (isCanvasLocked || !state.fromHandle || !state.fromNode) return;
      const { nodes: graphNodes, edges: graphEdges } = useWorkflowStore.getState();
      const fromHandleId = state.fromHandle.id ?? '';

      if (state.toHandle && state.toNode) {
        if (state.isValid) return;
        const reason = explainConnection(
          {
            source: state.fromNode.id,
            sourceHandle: fromHandleId,
            target: state.toNode.id,
            targetHandle: state.toHandle.id ?? null,
          },
          graphNodes as WorkflowNode[],
          graphEdges
        );
        if (!reason || reason.kind === 'unknown') return;
        if (reason.kind === 'self') toast.warning(t('CANVAS.CONNECTION_REJECTED_SELF'));
        else if (reason.kind === 'full')
          toast.warning(
            t('CANVAS.CONNECTION_REJECTED_FULL', { count: reason.max, target: reason.targetLabel })
          );
        else
          toast.warning(
            t('CANVAS.CONNECTION_REJECTED_TYPE', {
              target: reason.targetLabel,
              expected: reason.expected.join(' | '),
              got: reason.got.join(' | '),
            })
          );
        return;
      }

      // Dropped on the pane. Only source→target makes sense to extend forward.
      if (state.fromHandle.type !== 'source' || !reactFlowInstance) return;
      const sourceNode = graphNodes.find((n) => n.id === state.fromNode?.id);
      if (!sourceNode) return;
      const outputs = [
        ...sourceNode.data.config.outputs,
        ...(sourceNode.data.dynamicOutputs ?? []).map((o) => ({ ...o, dataTypes: ['any'] })),
      ];
      const output = outputs.find((h) => h.id === fromHandleId);
      const { clientX, clientY } =
        'changedTouches' in event ? event.changedTouches[0] : (event as MouseEvent);
      setQuickAdd({
        screen: { x: clientX, y: clientY },
        flow: reactFlowInstance.screenToFlowPosition({ x: clientX, y: clientY }),
        source: {
          nodeId: sourceNode.id,
          handleId: fromHandleId,
          dataTypes: output?.dataTypes?.length ? output.dataTypes : ['any'],
        },
      });
    },
    [isCanvasLocked, reactFlowInstance, t]
  );

  /** Quick-add pick: add the node at the drop point and connect it, as one undo step. */
  const onQuickAddPick = useCallback(
    (node: NodeSummary, inputName: string) => {
      const a = quickAdd;
      setQuickAdd(null);
      if (!a) return;
      const { actions } = useWorkflowStore.getState();
      const before = new Set(useWorkflowStore.getState().nodes.map((n) => n.id));
      actions.addNode(toAddNodeSpec(node), a.flow);
      recordRecentNode(node.nodeId);
      const added = useWorkflowStore.getState().nodes.find((n) => !before.has(n.id));
      if (!added) return;
      // The edge belongs to the same intent as the add: no second checkpoint.
      const { edges: current } = useWorkflowStore.getState();
      actions.setEdges([
        ...current,
        {
          id: `${a.source.nodeId}-${a.source.handleId}-${added.id}-${inputName}`,
          source: a.source.nodeId,
          sourceHandle: a.source.handleId,
          target: added.id,
          targetHandle: inputName,
        },
      ]);
    },
    [quickAdd]
  );

  // Deleting is the one destructive action a stray keypress can perform, so
  // it announces itself with the way back. Fired from the store's `remove`
  // checkpoint path rather than from each delete site, so the Delete key,
  // the trash button, the context menu and deleteElements all get it.
  const nodeCountRef = useRef(nodes.length);
  useEffect(() => {
    const before = nodeCountRef.current;
    nodeCountRef.current = nodes.length;
    const removed = before - nodes.length;
    // Only user deletions: a pipeline load/reset swaps the whole graph and
    // has no undo point to offer.
    if (removed > 0 && useWorkflowStore.getState().past.length > 0 && before > 0) {
      toast.info(t('CANVAS.DELETED_NODES', { count: removed }), {
        action: { label: t('CANVAS.UNDO'), onClick: () => commands.undo() },
        duration: 6000,
      });
    }
  }, [nodes.length, commands, t]);

  // Derived "runs per chunk" links from each map node to its processor. Render
  // only — they are generated from the map node's configuration, so they never
  // enter the store and can never be serialized into the saved pipeline.
  //
  // Edges are then given the colour of the data they carry and faded when they
  // are not attached to the current selection (see utils/edgeStyling), so a
  // lane can be traced through a dense graph.
  const edgesWithProcessorLinks = useMemo(() => {
    // `selected` is set by React Flow on the rendered node, not by the store's
    // own node shape, so it is read defensively.
    const selectedNodeIds = new Set(
      nodes.filter((n) => (n as unknown as { selected?: boolean }).selected).map((n) => n.id)
    );
    return styleEdges(
      nodes as unknown as StyleableNode[],
      [
        ...blockView.edges,
        ...mapProcessorEdges(
          nodes as unknown as ConnectivityNode[],
          t('CANVAS.MAP.RUNS_PER_CHUNK')
        ),
      ] as unknown as Edge[],
      { selectedNodeIds }
    );
  }, [blockView.edges, nodes, t]);

  // Live test-run execution rails for the on-node preview region:
  // the inherited timeline polling keys steps by SFN step name
  // (== the serializer alias) and carries nodeInstanceId when the middleware
  // recorded one. Null outside a test run — nodes render pure authoring mode.
  const { data: liveTimeline } = useExecutionTimeline(testExecutionId ?? undefined, true);
  const canvasExecutionValue = useMemo<CanvasExecutionContextValue | null>(() => {
    if (!pipelineId || !testExecutionId) return null;
    const byInstance = new Map(
      (liveTimeline ?? [])
        .filter((s) => s.nodeInstanceId)
        .map((s) => [s.nodeInstanceId as string, s])
    );
    const byAlias = new Map((liveTimeline ?? []).map((s) => [s.stepName, s]));
    return {
      pipelineId,
      executionId: testExecutionId,
      live: true,
      stepFor: (instanceId, alias) =>
        byInstance.get(instanceId) ?? (alias ? byAlias.get(alias) : undefined),
    };
  }, [pipelineId, testExecutionId, liveTimeline]);

  const handleDeployClick = useCallback(() => {
    setIsDeployModalOpen(true);
  }, []);

  // Test button: save the canvas first (the draft route snapshots the
  // saved configuration server-side), then open the draft-test dialog.
  const handleTestClick = useCallback(async () => {
    try {
      await pipelineApi.savePipeline(savePayload);
    } catch (error) {
      reportSaveFailure(error, 'CANVAS.SAVE_ERROR');
      logger.error('[WorkflowCanvas] Pre-test save failed', { error });
      return;
    }
    useWorkflowStore.getState().actions.markSaved();
    getSaveIssuesActions().clear();
    setIsTestDialogOpen(true);
  }, [pipelineApi, savePayload, reportSaveFailure]);

  const handleOverlayClose = useCallback(() => {
    if (!pipelineId) return;
    setTestExecutionArn(pipelineId, null);
    setTestExecutionId(pipelineId, null);
  }, [pipelineId, setTestExecutionArn, setTestExecutionId]);

  const handleDeployConfirm = useCallback(async () => {
    let result: Awaited<ReturnType<typeof pipelineApi.deployPipeline>>;
    try {
      result = await pipelineApi.deployPipeline(savePayload);
    } catch (error) {
      reportSaveFailure(error, 'CANVAS.DEPLOY_ERROR');
      logger.error('[WorkflowCanvas] Deploy failed', { error });
      return { ok: false as const, error: saveFailureText(error) };
    }
    // Deploy persists the latest canvas first (PATCH), so the canvas is now
    // the saved baseline — clear the dirty flag so the "Draft changes" badge
    // clears once deployment starts.
    useWorkflowStore.getState().actions.markSaved();
    getSaveIssuesActions().clear();
    toast.success(t('CANVAS.DEPLOY_SUCCESS'));
    const deployedId =
      result && typeof result === 'object' && 'pipelineId' in result
        ? ((result as { pipelineId?: string }).pipelineId ?? undefined)
        : undefined;
    logger.info('[WorkflowCanvas] Pipeline deployed', { id: deployedId });

    // For a brand-new pipeline, navigate to the edit route so deployment
    // status polling (useDeploymentPolling) can track the new pipeline ID
    // and the header badge reflects the real deployment status.
    if (!pipelineId && deployedId) {
      navigate({
        to: '/workflows/canvas/$pipelineId',
        params: { pipelineId: deployedId },
      } as never);
    }
    return { ok: true as const, pipelineId: deployedId ?? pipelineId };
  }, [pipelineApi, savePayload, navigate, pipelineId, t, reportSaveFailure]);

  // Let the assistant save and deploy this canvas (frontend tools), each after the user
  // agrees on a card in the chat. Registered beside canvas_get_pipeline/apply_edits.
  useEffect(() => {
    if (!catalogNodes) return;
    const deps = {
      pipelineId: pipelineId ?? null,
      catalog: catalogNodes as never,
      save: handleSave,
      deploy: handleDeployConfirm,
      confirm: confirmToolAction,
      t: t as never,
    };
    return useFrontendToolRegistry.getState().register({
      canvas_save: (args, { toolCallId }) => saveCanvasTool(deps, args, toolCallId),
      canvas_deploy: (args, { toolCallId }) => deployCanvasTool(deps, args, toolCallId),
    });
  }, [catalogNodes, pipelineId, handleSave, handleDeployConfirm, t]);

  // Show loading state while fetching pipeline data for edit mode
  if (pipelineId && pipelineApi.isLoading) {
    return (
      <div className="w-full h-full flex items-center justify-center bg-wf-canvas-bg">
        <div className="flex flex-col items-center gap-3">
          <Spinner size="lg" label={t('CANVAS.LOADING_PIPELINE')} />
          <p className="text-[var(--color-text-secondary)] text-sm">
            {t('CANVAS.LOADING_PIPELINE')}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div
      ref={reactFlowWrapper}
      className="w-full h-full relative"
      data-onboarding="canvas-surface"
      // Override the static --wf-nav-offset with the live rail width + a 16px
      // gap so the chrome always clears the (dynamically sized) sidebar.
      style={{ '--wf-nav-offset': `${sidebarWidth + 16}px` } as CSSProperties}
    >
      <NodeSettingsContext.Provider value={nodeSettingsContextValue}>
        <CanvasExecutionContext.Provider value={canvasExecutionValue}>
          <NodeUpdateAvailabilityProvider pipelineId={pipelineId}>
            <ReactFlow
              nodes={blockView.nodes}
              edges={edgesWithProcessorLinks}
              onNodesChange={onNodesChangeViaBlocks}
              onNodeDragStart={onNodeDragStart}
              onEdgesChange={onEdgesChangeViaBlocks}
              onConnect={onConnectViaBlocks}
              onConnectEnd={onConnectEnd}
              isValidConnection={isValidConnection}
              onInit={setReactFlowInstance}
              onDrop={onDrop}
              onDragOver={onDragOver}
              onSelectionChange={onSelectionChange as OnSelectionChangeFunc}
              onNodeDoubleClick={onNodeDoubleClick}
              onNodeContextMenu={onNodeContextMenu}
              deleteKeyCode={isCanvasLocked ? null : ['Delete', 'Backspace']}
              nodeTypes={nodeTypes}
              edgeTypes={edgeTypes}
              nodesDraggable={!isCanvasLocked}
              nodesConnectable={!isCanvasLocked}
              elementsSelectable={!isCanvasLocked}
              panOnDrag={!isCanvasLocked}
              zoomOnScroll={!isCanvasLocked}
              zoomOnPinch={!isCanvasLocked}
              // Double-click on a node opens its settings (onNodeDoubleClick);
              // letting it also zoom the viewport put the graph somewhere else
              // under the modal. Double-click on the pane still fits nothing.
              zoomOnDoubleClick={false}
              snapToGrid
              snapGrid={[16, 16]}
              fitView
              fitViewOptions={fitViewOptions}
              className="bg-wf-canvas-bg"
            >
              <Background gap={16} size={1} color="var(--color-border)" />
              <MiniMap
                position="bottom-left"
                nodeColor={(node: Node) => {
                  const data = node.data as unknown as NodeData;
                  return data?.config?.color || 'var(--color-text-secondary)';
                }}
                maskColor="var(--overlay-medium)"
                style={{ backgroundColor: 'transparent', left: 'var(--wf-nav-offset)' }}
                className="!bg-[var(--surface-bg)] surface-backdrop rounded-lg border border-[var(--surface-border)] [&_.react-flow\_\_minimap-mask]:!fill-surface/60"
              />
              {/* Custom horizontal controls strip sitting directly above the minimap.
            We use our own Button primitives (via useReactFlow) instead of the
            stock <Controls> so the styling matches the rest of the canvas
            chrome and we get proper tooltips + i18n. */}
              <CanvasControls
                isLocked={isCanvasLocked}
                onToggleLock={() => setIsCanvasLocked((v) => !v)}
                onAutoOrganize={handleAutoOrganize}
                autoOrganizeDisabled={isCanvasLocked || nodes.length < 2}
                onUndo={commands.undo}
                onRedo={commands.redo}
                undoDisabled={isCanvasLocked || !canUndo}
                redoDisabled={isCanvasLocked || !canRedo}
                className="absolute z-10"
                style={{
                  // Align flush-left with the top-left WorkflowHeader, which
                  // also uses --wf-nav-offset. React Flow's bottom-left panel
                  // margin is neutralized in workflow-canvas.css so this
                  // value is authoritative (no hidden ~15px shim).
                  left: 'var(--wf-nav-offset)',
                  bottom: 'calc(var(--wf-minimap-height) + 2px)',
                }}
              />
            </ReactFlow>

            {contextMenu && (
              <NodeContextMenu
                state={contextMenu}
                readOnly={isCanvasLocked}
                onOpenSettings={openSettingsById}
                onDuplicate={(id) => commands.duplicate([id])}
                onCopy={(id) => {
                  const n = commands.copy([id]);
                  if (n) toast.success(t('CANVAS.COPIED_NODES', { count: n }));
                }}
                onCopyInstanceId={copyInstanceId}
                onDelete={(id) => commands.remove([id])}
                onDeleteBlock={deleteBlock}
                onUngroupBlock={ungroupBlock}
                onSaveAsBlock={(id) => {
                  const selected = useWorkflowStore
                    .getState()
                    .nodes.filter((n) => (n as { selected?: boolean }).selected)
                    .map((n) => n.id);
                  setSaveBlockIds(selected.includes(id) ? selected : [id, ...selected]);
                }}
                onClose={() => setContextMenu(null)}
              />
            )}

            {wiring && (
              <BlockWiringPrompt
                blockName={wiring.blockName}
                needs={wiring.needs}
                at={wiring.at}
                onConnect={(added) => {
                  useWorkflowStore.getState().actions.addEdges(added);
                  toast.success(t('BLOCKS.WIRED', { count: added.length }));
                  setWiring(null);
                }}
                onDismiss={() => setWiring(null)}
              />
            )}

            {saveBlockIds && (
              <SaveBlockDialog
                isOpen
                selectedIds={saveBlockIds}
                onClose={() => setSaveBlockIds(null)}
                onSaved={(_, name) => toast.success(t('BLOCKS.SAVED', { name }))}
              />
            )}

            {quickAdd && (
              <QuickAddPopover
                anchor={quickAdd}
                onPick={onQuickAddPick}
                onClose={() => setQuickAdd(null)}
              />
            )}

            {/* Node Palette */}
            {/* Node Palette */}
            <NodePalette isOpen={isPaletteOpen} onToggle={() => setIsPaletteOpen(!isPaletteOpen)} />

            {/* Workflow Header */}
            <WorkflowHeader
              pipelineId={pipelineId}
              onVersionHistoryClick={() => setIsVersionHistoryOpen(true)}
              onRunsClick={() => setIsRunsDockOpen(true)}
              onStateClick={() => setIsStateOpen(true)}
              onTestClick={pipelineId ? handleTestClick : undefined}
              onDeployClick={handleDeployClick}
              onSaveClick={handleSave}
              onDiscardClick={pipelineId ? handleDiscard : undefined}
              isSaving={pipelineApi.isSaving}
            />

            {/* Redeploy banner — server-authoritative "saved config differs from
              deployed" nudge. Centered below the header; only for a deployed
              pipeline whose persisted config has drifted (has_changes). */}
            {pipelineId && (
              <div
                className="absolute top-20 z-10 flex justify-center"
                style={{ left: 'var(--wf-nav-offset)', right: '1rem' }}
              >
                <RedeployBanner pipelineId={pipelineId} />
              </div>
            )}

            {/* The node settings panel: a centered modal (a docked right-side
              inspector collided with the palette on the same edge). It edits a
              draft and commits it to the canvas as one undo step on Save. */}
            {selectedNodeForSettings && (
              <NodePanel
                isOpen
                onClose={() => setSelectedNodeForSettings(null)}
                instanceId={selectedNodeForSettings.instanceId}
                pipelineId={pipelineId}
                isImported={Boolean(pipelineApi.pipeline?.sourceTemplateId)}
              />
            )}

            {/* Version History Modal */}
            <VersionHistoryModal
              isOpen={isVersionHistoryOpen}
              onClose={() => setIsVersionHistoryOpen(false)}
              pipelineId={pipelineId}
              onRestore={pipelineId ? handleRestoreVersion : undefined}
              isRestoring={pipelineApi.isRestoring}
            />

            {/* Pipeline state: settings and the read-only state browser. */}
            {pipelineId && isStateOpen && (
              <PipelineStateDialog
                pipelineId={pipelineId}
                isOpen={isStateOpen}
                onClose={() => setIsStateOpen(false)}
                initialSelection={initialStateSelection}
              />
            )}

            {/* Pipeline execution-history dock → canvas Visual Replay. */}
            {pipelineId && (
              <PipelineRunsDock
                pipelineId={pipelineId}
                // The editor is where test runs are started, so the run just
                // made by "Run Test" has to be in the list it opens.
                defaultIncludeTest
                isOpen={isRunsDockOpen}
                onClose={() => setIsRunsDockOpen(false)}
              />
            )}

            {/* Deployment Confirm Modal */}
            <DeploymentConfirmModal
              isOpen={isDeployModalOpen}
              onClose={() => setIsDeployModalOpen(false)}
              onConfirm={handleDeployConfirm}
              pipelineName={metadata.name}
              nodeCount={nodes.length}
            />

            {/* Draft test dialog — snapshot → ephemeral test run. */}
            {pipelineId && (
              <TestPipelineDialog
                pipelineId={pipelineId}
                isOpen={isTestDialogOpen}
                onClose={() => setIsTestDialogOpen(false)}
                nodes={nodes.map((n) => {
                  const data = n.data as NodeData | undefined;
                  return {
                    id: n.id,
                    alias: (data?.alias as string | undefined) ?? n.id,
                    label: (data?.label as string | undefined) ?? n.id,
                  };
                })}
              />
            )}

            {/* Live test-execution overlay — per-node status,
            timings, and inspectable output summaries via the timeline rails. */}
            {pipelineId && testExecutionArn && (
              <ExecutionOverlay
                pipelineId={pipelineId}
                executionArn={testExecutionArn}
                executionId={testExecutionId}
                onClose={handleOverlayClose}
              />
            )}
          </NodeUpdateAvailabilityProvider>
        </CanvasExecutionContext.Provider>
      </NodeSettingsContext.Provider>
    </div>
  );
};

export default WorkflowCanvas;
