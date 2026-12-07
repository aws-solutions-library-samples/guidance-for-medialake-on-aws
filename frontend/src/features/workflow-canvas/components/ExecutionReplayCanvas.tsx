/**
 * ExecutionReplayCanvas — read-only "as-ran" replay of a historical execution
 * on the pipeline canvas (Visual Replay).
 *
 * Hydrates the graph from the execution's as-ran snapshot (the pipeline
 * definition at the version that ran, NOT the current one) and overlays each
 * node's run status from the persisted step timeline. Fully read-only: no
 * palette / save / deploy, no drag/connect; pan/zoom + node-click stay live so
 * the run is inspectable (canvasExecutionModel.chromeForMode).
 */

import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import {
  ReactFlow,
  Background,
  MiniMap,
  useReactFlow,
  type FitViewOptions,
  type Node,
  type NodeChange,
  type NodeDimensionChange,
  type Edge,
  type NodeMouseHandler,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import '../styles/workflow-canvas.css';

import { AINode } from './AINode';
import { DeletableEdge } from './DeletableEdge';
import { WaveGroupNode, type WaveGroupNodeData } from './WaveGroupNode';
import { ReplayNodeDetail, type ReplayNodeDetailData } from './ReplayNodeDetail';
import {
  CanvasExecutionContext,
  type CanvasExecutionContextValue,
} from '../context/canvasExecutionContext';
import { buildNodeConfig } from '../store/workflowStore';
import { carryHandles, withEdgeHandles } from '../utils/nodeSpec';
import { recomputeDynamicOutputs } from '../utils/dynamicOutputs';
import { deserializePipeline } from '../services/pipelineSerializer';
import { buildWaveGroupBoxes, chromeForMode, modeBanner } from '../utils/canvasExecutionModel';
import { EDITOR_LAYOUT_OPTIONS, getLayoutedElements } from '../utils/autoLayout';
import { useLeftMenuSidebarWidth } from '@/features/layout';
import { CanvasControls } from './CanvasControls';
import { styleEdges, type StyleableNode } from '../utils/edgeStyling';
import { useNodes } from '../api/nodeHooks';
import {
  useExecution,
  useExecutionSnapshot,
  useExecutionTimeline,
  RedriveDialog,
  AbortDialog,
  isRunTerminal,
} from '@/features/pipelines';
import {
  usePlaybackState,
  usePlaybackEvents,
  flattenPlaybackEvents,
} from '@/features/pipelines/api/playback';
import { PlaybackClockBar } from './PlaybackClockBar';
import { playbackGate, clockBounds, deriveStatusesAt } from '../utils/playbackClockModel';
import { mapProcessorEdges, type ConnectivityNode } from '../utils/graphConnectivity';
import {
  fanOutSummaries,
  fanOutTotal,
  fanOutChipLabel,
  fanOutChipTitle,
} from '../utils/fanOutModel';
import { Spinner, Button } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { RefreshCw, XCircle, History } from 'lucide-react';
import { useNavigate } from '@tanstack/react-router';
import { usePipelinePermissions } from '@/authorization/hooks/usePipelinePermissions';
import { useI18n } from '@/i18n';
import type { NodeData, NodeStatus } from '../types';
import type {
  PipelineConfiguration,
  NodeStatus as ExecNodeStatus,
} from '@/features/pipelines/types';

const nodeTypes = { aiNode: AINode, waveGroup: WaveGroupNode };
const edgeTypes = { default: DeletableEdge };

/** Lift computed wave boxes into decorative React Flow background nodes. */
function toWaveGroupNodes(
  timeline: Array<{ stepName: string; isWave?: boolean; waveMembers?: string[]; status?: string }>,
  memberNodes: Node[]
): Node[] {
  const positioned = memberNodes.map((n) => {
    const data = n.data as Record<string, unknown>;
    return {
      id: n.id,
      position: n.position,
      alias: (data.__replayAlias as string) ?? n.id,
    };
  });
  return buildWaveGroupBoxes(timeline, positioned).map(
    (box) =>
      ({
        id: box.id,
        type: 'waveGroup',
        position: box.position,
        draggable: false,
        selectable: false,
        focusable: false,
        zIndex: -1,
        data: {
          waveName: box.waveName,
          waveNumber: box.waveNumber,
          status: box.status,
          width: box.width,
          height: box.height,
        } satisfies WaveGroupNodeData,
      }) as Node
  );
}

/** Human duration from milliseconds (compact: 3.3s / 1m 5s). */
function durationLabel(ms: number | undefined): string | undefined {
  if (ms == null) return undefined;
  const s = ms / 1000;
  if (s < 60) return `${s < 10 ? s.toFixed(1) : Math.round(s)}s`;
  const m = Math.floor(s / 60);
  return `${m}m ${Math.round(s % 60)}s`;
}

/** Map the execution step status (8-state) → the AINode 4-state status vocab. */
function toNodeStatus(stepStatus: string | undefined): NodeStatus {
  switch (stepStatus) {
    case 'running':
      return 'running';
    case 'succeeded':
    case 'reused':
      return 'success';
    case 'failed':
    case 'timed_out':
    case 'aborted':
      return 'error';
    default:
      return 'idle'; // pending / skipped / unknown → neutral
  }
}

interface ExecutionReplayCanvasProps {
  executionId: string;
  /** Non-terminal executions poll the timeline so statuses advance live. */
  live?: boolean;
  /** Deep link: open this step's drawer once the timeline has loaded. */
  initialStepName?: string;
  /** Deep link: which inspector tab the drawer opens on. */
  initialTab?: string;
}

export function ExecutionReplayCanvas({
  executionId,
  live = false,
  initialStepName,
  initialTab,
}: ExecutionReplayCanvasProps) {
  const sidebarWidth = useLeftMenuSidebarWidth();
  // The canvas is `fixed inset-0`, so it runs UNDER the navigation rail and its
  // open lane. A plain fitView centred the graph on the whole container and
  // tucked the first node behind the lane at every viewport (found live). Fit
  // inside the visible region instead: the rail + lane on the left, the mode
  // banner above, the transport and minimap below.
  const fitViewOptions = useMemo<FitViewOptions>(
    () => ({
      padding: {
        left: `${sidebarWidth + 32}px`,
        top: '88px',
        right: '32px',
        bottom: '112px',
      },
    }),
    [sidebarWidth]
  );
  const { fitView } = useReactFlow();
  // Re-fit when the lane opens or closes after mount; the initial fit is the
  // ReactFlow `fitView` prop, so the first pass only records the width.
  const fittedWidthRef = useRef<number | null>(null);
  useEffect(() => {
    if (fittedWidthRef.current === null || fittedWidthRef.current === sidebarWidth) {
      fittedWidthRef.current = sidebarWidth;
      return;
    }
    fittedWidthRef.current = sidebarWidth;
    void fitView({ ...fitViewOptions, duration: 200 });
  }, [sidebarWidth, fitView, fitViewOptions]);
  const { t } = useI18n('workflows');
  const { data: snapshot, isLoading: snapLoading } = useExecutionSnapshot(executionId);
  const { data: timeline = [] } = useExecutionTimeline(executionId, live);
  const { data: execution } = useExecution(executionId);
  const { data: nodeCatalog, isLoading: catalogLoading } = useNodes();
  const [detail, setDetail] = useState<ReplayNodeDetailData | null>(null);
  // Set once the user closes the drawer, so a `?step=` deep link is not
  // re-applied on the next render and cannot be dismissed.
  const [deepLinkDismissed, setDeepLinkDismissed] = useState(false);
  // Canvas re-drive / abort: open the shared dialogs from the
  // replay view; a Re-run navigates to the new run, an Abort updates live.
  const [redriveOpen, setRedriveOpen] = useState(false);
  const [abortOpen, setAbortOpen] = useState(false);
  const navigate = useNavigate();
  // Re-drive and Abort are `pipelines:execute`; Playback is a read. A Viewer
  // reaches this canvas with `pipelines:read` and must not be offered the two
  // actions the API would refuse.
  const { canExecute } = usePipelinePermissions();

  // Recorded-time Playback: the clock derives node states from
  // the canonical event timeline, so the canvas renders only what was
  // recorded. Queries mount only when the user enters Playback mode.
  const [playbackMode, setPlaybackMode] = useState(false);
  const [clockPosition, setClockPosition] = useState<number | null>(null);
  const { data: playbackState } = usePlaybackState(playbackMode ? executionId : undefined, live);
  const eventsQuery = usePlaybackEvents(playbackMode ? executionId : undefined, {
    pageSize: 1000,
    live: live && playbackMode,
  });
  // Drain every page — the clock needs the whole recorded interval.
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = eventsQuery;
  useEffect(() => {
    if (playbackMode && hasNextPage && !isFetchingNextPage) void fetchNextPage();
  }, [playbackMode, hasNextPage, isFetchingNextPage, fetchNextPage]);
  const playbackEvents = useMemo(() => flattenPlaybackEvents(eventsQuery.data), [eventsQuery.data]);
  // The execution record's view of the run covers events-without-state.
  const executionTerminal = execution ? isRunTerminal(execution) : undefined;
  const gate = playbackGate({
    state: playbackState,
    eventCount: playbackEvents.length,
    eventsLoading: eventsQuery.isPending,
    eventsError: eventsQuery.isError,
    runTerminal: executionTerminal,
  });
  const bounds = useMemo(
    () => clockBounds(playbackState, playbackEvents),
    [playbackState, playbackEvents]
  );
  // Entering playback lands on the verified end (the run's final recorded frame).
  const positionMs = clockPosition ?? bounds?.endMs ?? 0;
  const clockActive = playbackMode && gate === 'scrub' && bounds !== null;
  const clockStatuses = useMemo(
    () => (clockActive ? deriveStatusesAt(playbackEvents, positionMs) : null),
    [clockActive, playbackEvents, positionMs]
  );

  const chrome = chromeForMode('replay');
  const banner = modeBanner('replay', { asRan: snapshot?.pipelineVersion ?? undefined });

  // The run's assets (subject + produced) — offered as playable in node detail.
  const assetIds = useMemo(() => {
    if (!execution) return [];
    const ids = new Set<string>(execution.involvedAssets ?? []);
    for (const a of execution.inputSubjects ?? []) if (a?.assetId) ids.add(a.assetId);
    for (const a of execution.producedAssets ?? []) if (a?.assetId) ids.add(a.assetId);
    return [...ids];
  }, [execution]);

  // Per-alias step record (status + timing) for overlays + node detail.
  const stepByAlias = useMemo(() => new Map(timeline.map((s) => [s.stepName, s])), [timeline]);

  // A map node's processor is recorded under the MAP's compiled step name
  // (`fan_out__chunk`), not under its own alias (`process_chunk`), so an
  // alias-only lookup left the node that actually ran N times with no status
  // and no duration while every ordinary sibling showed both (found live).
  // Falling back to the instance id recovers it. Only used when the alias finds
  // nothing, so the map node itself still resolves to its own prepare step
  // rather than to whichever of its phases happens to be last.
  const stepByInstance = useMemo(() => {
    const byInstance = new Map<string, (typeof timeline)[number]>();
    for (const step of timeline) {
      const instanceId = step.nodeInstanceId;
      if (!instanceId || byInstance.has(instanceId)) continue;
      byInstance.set(instanceId, step);
    }
    return byInstance;
  }, [timeline]);

  const resolveStep = useCallback(
    (alias: string | undefined, instanceId: string | undefined) =>
      (alias ? stepByAlias.get(alias) : undefined) ??
      (instanceId ? stepByInstance.get(instanceId) : undefined),
    [stepByAlias, stepByInstance]
  );

  // Recorded fan-out per map node: the chunk counts the run actually
  // reported. Bounded by the clock when scrubbing so "2 of 5" is the truth at
  // that instant rather than the final tally.
  const fanOut = useMemo(
    () => fanOutSummaries(timeline, playbackEvents, clockActive ? positionMs : undefined),
    [timeline, playbackEvents, clockActive, positionMs]
  );

  // Chunk totals alone, from the timeline only. Deliberately independent of the
  // clock: the derived edge is built in the structural pass, and making it
  // clock-dependent would rebuild every edge on every tick.
  const fanOutTotals = useMemo(() => {
    const totals = new Map<string, number>();
    for (const summary of fanOutSummaries(timeline).values()) {
      const total = fanOutTotal(summary);
      if (total !== undefined) totals.set(summary.alias, total);
    }
    return totals;
  }, [timeline]);

  // On-node preview region in replay: the same context
  // the live test-run canvas provides — one component, two body states.
  // Fetches travel the execution-scoped path.
  const replayPipelineId = execution?.pipelineId;
  const canvasExecutionValue = useMemo<CanvasExecutionContextValue | null>(() => {
    if (!replayPipelineId) return null;
    const byInstance = new Map(
      timeline.filter((s) => s.nodeInstanceId).map((s) => [s.nodeInstanceId as string, s])
    );
    return {
      pipelineId: replayPipelineId,
      executionId,
      live: !!live,
      stepFor: (instanceId, alias) =>
        byInstance.get(instanceId) ?? (alias ? stepByAlias.get(alias) : undefined),
    };
  }, [replayPipelineId, executionId, live, timeline, stepByAlias]);

  // Hydrate read-only nodes/edges from the as-ran snapshot, enriched with
  // catalog handle/display config (mirrors usePipelineApi.loadPipeline) and
  // overlaid with each node's FINAL run status keyed by alias == step_name.
  // Deliberately clock-independent: the recorded-time overlay is applied in a
  // second, identity-preserving pass below. Rebuilding these node objects on
  // every clock tick made React Flow re-adopt (and re-measure) all of them
  // each frame, so every node sat at visibility:hidden for the whole play —
  // the canvas went blank while the clock ran (found live).
  const { nodes: structuralNodes, edges } = useMemo<{ nodes: Node[]; edges: Edge[] }>(() => {
    if (!snapshot?.configuration) return { nodes: [], edges: [] };
    const config = snapshot.configuration as unknown as PipelineConfiguration;
    const { nodes: baseNodes, edges: baseEdges } = deserializePipeline(config);

    const summaryByNodeId = new Map((nodeCatalog ?? []).map((s) => [s.nodeId, s]));

    const enriched = baseNodes.map((node) => {
      const data = node.data as Partial<NodeData> & Record<string, unknown>;
      const alias = (data.alias as string | undefined) ?? node.id;
      const step = resolveStep(alias, node.id);
      // Final (end-of-run) status; the clock overlay is applied in the
      // identity-preserving pass below, never here.
      const status = toNodeStatus(step?.status);
      // As-ran type@version (from the snapshot node) + node run duration.
      const nodeType = (data.nodeType as string | undefined) ?? (data.type as string) ?? node.id;
      const version = (data.version as string | undefined) ?? '';
      const typeVersion = version ? `${nodeType}@${version}` : nodeType;
      const dur = durationLabel(step?.durationMs);

      let config2 = data.config;
      if (!config2) {
        const nodeId = (data.nodeId as string | undefined) ?? (data.nodeType as string);
        const summary = summaryByNodeId.get(nodeId);
        const conns = summary?.connections;
        config2 = buildNodeConfig({
          nodeId,
          version: (data.version as string | undefined) ?? summary?.latestVersion ?? '1.0.0',
          title: (data.label as string | undefined) ?? summary?.title ?? nodeId,
          category: (data.category as string | undefined) ?? summary?.category ?? 'flow',
          // The recorded edges may name handles the current catalog lacks
          // (not loaded, node gone, or renamed since this version ran).
          inputs: withEdgeHandles(
            carryHandles(conns?.inputs as never, false),
            baseEdges.filter((e) => e.target === node.id).map((e) => e.targetHandle),
            false
          ),
          outputs: withEdgeHandles(
            carryHandles(conns?.outputs as never, true),
            baseEdges.filter((e) => e.source === node.id).map((e) => e.sourceHandle),
            true
          ),
          dynamicOutputs: conns?.dynamic_outputs ?? conns?.dynamicOutputs,
        });
      }
      const dynamicOutputs = config2?.dynamicOutputSpec?.enabled
        ? recomputeDynamicOutputs(
            config2.dynamicOutputSpec,
            (data.fieldValues as Record<string, unknown> | undefined) ??
              (data.configuration as Record<string, unknown> | undefined) ??
              {}
          )
        : undefined;

      return {
        ...node,
        draggable: false,
        connectable: false,
        data: {
          ...data,
          config: config2,
          dynamicOutputs,
          status,
          // Overlay: compact type@version + duration under the label.
          // Carry the honest reuse label + provenance so
          // the node chassis status region renders the "Reused" tag.
          replayMeta: {
            typeVersion,
            durationLabel: dur,
            reused: Boolean(step?.reused || step?.status === 'reused'),
            reusedFromExecutionId: step?.reusedFromExecutionId,
          },
          // Carried for the node-click detail panel.
          __replayAlias: alias,
          __replayTypeVersion: typeVersion,
        },
      } as Node;
    });

    // Always laid out with the editor's own Auto-layout (same function, same
    // options): left to right, connected, never overlapping. A recording is not
    // an authoring surface, so its stored positions carry no intent worth
    // keeping over a clean, predictable layout — and "only when they overlap"
    // left it at the mercy of whatever positions a version happened to store.
    // Read-only: the pipeline definition is never touched. Clock-independent:
    // it runs inside the structural memo, so positions do not move per tick
    // (rebuilding node objects each tick blanked the canvas — see above).
    const { nodes: organized } = getLayoutedElements(enriched, baseEdges, EDITOR_LAYOUT_OPTIONS);

    // Wave containers (synthetic Parallel grouping) drawn behind their
    // members — the runtime concurrency, SFN-style (see WaveGroupNode). Built
    // from the organized nodes so the box bounds follow the tidied layout.
    const waveGroups = toWaveGroupNodes(timeline, organized);

    // This is a read-only view of an execution that already ran, so the shared
    // DeletableEdge must not offer its "×". Marking the edges non-deletable is
    // the explicit signal for that; `deleteKeyCode={null}` below only blocks the
    // keyboard path, not the inline button.
    const readOnlyEdges = baseEdges.map((edge) => ({ ...edge, deletable: false }));

    // Derived "runs per chunk" links (see utils/graphConnectivity): the map
    // processor is edgeless in the real graph, so without these it reads as an
    // unconnected node in the recording too. In Replay the label states the
    // ACTUAL fan-out ("Runs per chunk · ×5") — the count is recorded, so there
    // is no reason to show only the intent here.
    const aliasById = new Map(
      organized.map((n) => [n.id, ((n.data as Record<string, unknown>).alias as string) ?? n.id])
    );
    const processorLinks = mapProcessorEdges(
      organized as unknown as ConnectivityNode[],
      t('CANVAS.MAP.RUNS_PER_CHUNK'),
      (mapNodeId) => {
        const total = fanOutTotals.get(aliasById.get(mapNodeId) ?? mapNodeId);
        return total === undefined
          ? undefined
          : t('CANVAS.MAP.RUNS_PER_CHUNK_COUNT', { count: total });
      }
    );

    return {
      nodes: [...waveGroups, ...organized],
      // Same data-type edge colouring as the editor, so a lane looks the same
      // in a recording as it does while authoring. No selection emphasis here:
      // replay is read-only and the clock already carries the attention.
      edges: styleEdges(
        organized as unknown as StyleableNode[],
        [...readOnlyEdges, ...processorLinks] as Edge[]
      ),
    };
  }, [snapshot, resolveStep, nodeCatalog, timeline, fanOutTotals, t]);

  // Recorded-time Playback overlay: with the clock active, node state
  // is whatever the recorded events say at the clock instant — a step with no
  // recorded event yet renders idle, never its final state. Keyed on a stable
  // STATUS SIGNATURE rather than the per-tick Map object, so this memo (and
  // therefore every node object's identity) only changes when some node's
  // status actually transitions — React Flow keeps its measured internals
  // across clock ticks. Rebuilding all node objects each tick left the whole
  // canvas visibility:hidden for the entire play (found live).
  const statusSignature = useMemo(() => {
    if (!clockStatuses) return null;
    return [...clockStatuses.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([alias, status]) => `${alias}\u001f${status}`)
      .join('\u001e');
  }, [clockStatuses]);

  /**
   * Fan-out chip per NODE ID — shown on the map node AND on the node it runs
   * per chunk, since the processor is the one that actually ran N times.
   *
   * Signature-encoded for the same reason as `statusSignature`: the counts
   * change as the clock advances, and rebuilding every node object per tick is
   * what previously left the canvas blank for the whole play.
   */
  const chipSignature = useMemo(() => {
    if (fanOut.size === 0) return '';
    const aliasToId = new Map<string, string>();
    for (const node of structuralNodes) {
      const alias = (node.data as Record<string, unknown>).__replayAlias as string | undefined;
      if (alias) aliasToId.set(alias, node.id);
    }
    const processorByMapId = new Map(
      mapProcessorEdges(structuralNodes as unknown as ConnectivityNode[], '').map((e) => [
        e.source,
        e.target,
      ])
    );

    const parts: string[] = [];
    for (const summary of fanOut.values()) {
      const mapNodeId = aliasToId.get(summary.alias);
      if (!mapNodeId) continue;
      // `clockActive` is exactly "we are reading recorded events at an instant",
      // which is what makes a zero count evidence rather than absence.
      const labelOptions = { hasEventStream: clockActive };
      const label = fanOutChipLabel(summary, t, labelOptions);
      if (!label) continue;
      const title = fanOutChipTitle(summary, t, labelOptions);
      for (const id of [mapNodeId, processorByMapId.get(mapNodeId)]) {
        if (id) parts.push(`${id}\u001f${label}\u001f${title}`);
      }
    }
    return parts.sort().join('\u001e');
  }, [fanOut, structuralNodes, clockActive, t]);

  const statusedNodes = useMemo<Node[]>(() => {
    if (statusSignature === null && chipSignature === '') return structuralNodes;
    const statuses = new Map<string, string>(
      (statusSignature ?? '')
        .split('\u001e')
        .filter(Boolean)
        .map((pair) => {
          const cut = pair.indexOf('\u001f');
          return [pair.slice(0, cut), pair.slice(cut + 1)] as [string, string];
        })
    );
    const chips = new Map<string, { label: string; title: string }>(
      chipSignature
        .split('\u001e')
        .filter(Boolean)
        .map((part) => {
          const [id, label, title] = part.split('\u001f');
          return [id, { label, title }] as [string, { label: string; title: string }];
        })
    );
    return structuralNodes.map((node) => {
      const data = node.data as Partial<NodeData> & Record<string, unknown>;
      // Only real pipeline nodes carry the replay alias — wave containers
      // (synthetic grouping) have no recorded status and keep their identity.
      const alias = data.__replayAlias as string | undefined;
      const chip = chips.get(node.id);
      if (!alias && !chip) return node;
      // With no clock the structural status already stands; only the clock
      // overlay may override it.
      const status = statusSignature === null ? data.status : (statuses.get(alias ?? '') ?? 'idle');
      const sameStatus = data.status === status;
      const sameChip = data.replayMeta?.fanOutLabel === chip?.label;
      if (sameStatus && sameChip) return node;
      return {
        ...node,
        data: {
          ...data,
          status,
          replayMeta: {
            ...data.replayMeta,
            fanOutLabel: chip?.label,
            fanOutTitle: chip?.title,
          },
        },
      } as Node;
    });
  }, [structuralNodes, statusSignature, chipSignature]);

  // Measured node sizes, written back from React Flow's `dimensions` changes.
  //
  // `nodes` is a controlled prop here and there was no onNodesChange, so the
  // sizes React Flow measures after mount were never stored on the node
  // objects. The canvas itself does not care — it measures the DOM — but the
  // MiniMap draws from `node.measured`, so it rendered an empty panel on every
  // execution / replay view (found via "View on canvas": panel present, zero
  // minimap nodes). Only `dimensions` changes are accepted: this view is
  // read-only, and select/position/remove stay React Flow's business.
  const [measured, setMeasured] = useState<Map<string, { width: number; height: number }>>(
    () => new Map()
  );
  const onNodesChange = useCallback((changes: NodeChange[]) => {
    const dims = changes.filter(
      (c): c is NodeDimensionChange => c.type === 'dimensions' && !!c.dimensions
    );
    if (dims.length === 0) return;
    setMeasured((prev) => {
      let next: Map<string, { width: number; height: number }> | null = null;
      for (const c of dims) {
        const cur = prev.get(c.id);
        const { width, height } = c.dimensions!;
        if (cur && cur.width === width && cur.height === height) continue;
        // `??=` keeps the React Compiler from optimizing the whole component.
        if (!next) next = new Map(prev);
        next.set(c.id, { width, height });
      }
      return next ?? prev;
    });
  }, []);

  const nodes = useMemo<Node[]>(() => {
    const withStatus = statusedNodes;
    if (measured.size === 0) return withStatus;
    return withStatus.map((node) => {
      const m = measured.get(node.id);
      if (!m) return node;
      const cur = node.measured;
      if (cur && cur.width === m.width && cur.height === m.height) return node;
      return { ...node, measured: { width: m.width, height: m.height } };
    });
  }, [statusedNodes, measured]);

  // Deep link (`?step=…`): the drawer contents for the step the URL named.
  // DERIVED during render rather than pushed into state from an effect — the
  // timeline arrives asynchronously, so an effect would setState on load and
  // cascade an extra render. Stays null until the step row and the run's pipeline
  // are both known, and null for a step name absent from this run, so a stale or
  // hand-edited link opens nothing instead of an empty drawer.
  const deepLinkDetail = useMemo<ReplayNodeDetailData | null>(() => {
    if (!initialStepName || !replayPipelineId) return null;
    const step = stepByAlias.get(initialStepName);
    if (!step) return null;
    const node = nodes.find(
      (n) => (n.data as Record<string, unknown>).__replayAlias === initialStepName
    );
    const data = (node?.data ?? {}) as Record<string, unknown>;
    return {
      label: (data.label as string) ?? initialStepName,
      typeVersion: (data.__replayTypeVersion as string) ?? initialStepName,
      status: step.status as ExecNodeStatus | undefined,
      startTime: step.startTime,
      endTime: step.endTime,
      durationLabel: durationLabel(step.durationMs),
      assetIds,
      pipelineId: replayPipelineId,
      executionId,
      stepName: step.stepName,
      attempt: step.attempt,
    };
  }, [initialStepName, stepByAlias, nodes, replayPipelineId, executionId, assetIds]);

  // A node the user clicked always wins over the link; once the drawer has been
  // dismissed the link is spent, so it does not spring back open.
  const activeDetail = detail ?? (deepLinkDismissed ? null : deepLinkDetail);

  // Node click → open the step-detail drawer: identity, timing, assets.
  const onNodeClick: NodeMouseHandler = useCallback(
    (_e, node) => {
      const data = node.data as Record<string, unknown>;
      const alias = (data.__replayAlias as string) ?? node.id;
      const step = stepByAlias.get(alias);
      setDetail({
        label: (data.label as string) ?? alias,
        typeVersion: (data.__replayTypeVersion as string) ?? alias,
        status: step?.status as ExecNodeStatus | undefined,
        startTime: step?.startTime,
        endTime: step?.endTime,
        durationLabel: durationLabel(step?.durationMs),
        assetIds,
        // Step identity, so the drawer can mount the shared inspector. Only
        // present when this node actually ran (`step` resolved) and the run's
        // pipeline is known — a node with no step row has no evidence to show.
        pipelineId: step && replayPipelineId ? replayPipelineId : undefined,
        executionId: step ? executionId : undefined,
        stepName: step?.stepName,
        attempt: step?.attempt,
      });
    },
    [stepByAlias, assetIds, replayPipelineId, executionId]
  );

  if (snapLoading || catalogLoading) {
    return (
      <div className="flex h-full items-center justify-center">
        <Spinner size="lg" />
      </div>
    );
  }

  return (
    <CanvasExecutionContext.Provider value={canvasExecutionValue}>
      <div
        className="w-full h-full relative"
        style={{ '--wf-nav-offset': `${sidebarWidth + 16}px` } as CSSProperties}
      >
        {/* Replay mode banner (read-only lock + as-ran version). */}
        {banner && (
          <div
            className="absolute top-3 left-1/2 z-20 -translate-x-1/2 rounded-full border border-border bg-surface/90 px-4 py-1.5 text-sm text-text shadow-sm surface-backdrop"
            role="status"
          >
            <span className="font-medium">{t(banner.labelKey)}</span>
            {banner.asRanVersion != null && (
              <span className="ml-2 text-text-secondary">
                {t('PIPELINES.EXECUTIONS.TABLE.VERSION_VALUE', { version: banner.asRanVersion })}
              </span>
            )}
            {snapshot && !snapshot.isAsRan && (
              <span className="ml-2 text-wf-status-warning">
                {t('CANVAS.EXECUTION.CURRENT_DEF_FALLBACK')}
              </span>
            )}
          </div>
        )}

        {/* Canvas re-drive / abort actions. Re-drive on terminal
          runs, Abort on a running run — the same dialogs used in the list. */}
        {execution && (
          <div className="absolute top-3 right-3 z-20 flex gap-2">
            <Button
              size="sm"
              variant={playbackMode ? 'primary' : 'outline'}
              onPress={() => {
                setPlaybackMode((mode) => !mode);
                setClockPosition(null);
              }}
            >
              <History size={15} aria-hidden="true" />
              {playbackMode
                ? t('PIPELINES.PLAYBACK.CLOCK.EXIT')
                : t('PIPELINES.PLAYBACK.CLOCK.MODE')}
            </Button>
            {canExecute &&
              (execution.status === 'running' ? (
                <Button size="sm" variant="danger" onPress={() => setAbortOpen(true)}>
                  <XCircle size={15} aria-hidden="true" />
                  {t('PIPELINES.EXECUTIONS.ROW_ACTIONS.ABORT')}
                </Button>
              ) : (
                <Button size="sm" variant="primary" onPress={() => setRedriveOpen(true)}>
                  <RefreshCw size={15} aria-hidden="true" />
                  {t('PIPELINES.EXECUTIONS.ROW_ACTIONS.REDRIVE')}
                </Button>
              ))}
          </div>
        )}

        <ReactFlow
          nodes={nodes}
          edges={edges}
          onNodesChange={onNodesChange}
          nodeTypes={nodeTypes}
          edgeTypes={edgeTypes}
          nodesDraggable={!chrome.editLocked}
          nodesConnectable={!chrome.editLocked}
          elementsSelectable
          edgesFocusable={false}
          deleteKeyCode={null}
          onNodeClick={onNodeClick}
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
            // Clear the fixed left navigation rail, as the edit canvas does.
            // Without the offset the minimap rendered at x=0 — present in the
            // DOM, invisible behind the rail — on every replay/history view.
            style={{ backgroundColor: 'transparent', left: 'var(--wf-nav-offset)' }}
            className="!bg-[var(--surface-bg)] surface-backdrop rounded-lg border border-[var(--surface-border)]"
          />
          <CanvasControls
            isLocked
            onToggleLock={() => {}}
            className="absolute z-10"
            style={{
              left: 'var(--wf-nav-offset)',
              bottom: 'calc(var(--wf-minimap-height) + 2px)',
            }}
          />
        </ReactFlow>

        {/* Node-click step detail: version, timing, playable assets. */}
        <ReplayNodeDetail
          detail={activeDetail}
          onClose={() => {
            setDetail(null);
            setDeepLinkDismissed(true);
          }}
          defaultTab={initialTab}
        />

        {/* Recorded-time transport: scrub/play once the run has ended
            (coverage badge says how complete the recording is); a labeled live
            overlay while the run is still recording. */}
        {playbackMode && eventsQuery.isError && (
          <div
            className={[
              'absolute bottom-3 left-1/2 z-20 -translate-x-1/2',
              surfaceClasses('raised', { rounded: 'md' }),
              'flex items-center gap-3 px-3 py-1.5',
            ].join(' ')}
            role="alert"
            data-testid="playback-load-error"
          >
            <span className="text-xs text-text-secondary">
              {t('PIPELINES.PLAYBACK.CLOCK.LOAD_ERROR')}
            </span>
            <Button size="sm" variant="outline" onPress={() => void eventsQuery.refetch()}>
              {t('PIPELINES.PLAYBACK.CLOCK.RETRY')}
            </Button>
          </div>
        )}
        {playbackMode && !eventsQuery.isError && (
          <div className="absolute bottom-3 left-1/2 z-20 -translate-x-1/2">
            <PlaybackClockBar
              gate={gate}
              bounds={bounds}
              positionMs={positionMs}
              onPositionChange={setClockPosition}
              playback={playbackState?.playback}
              terminal={playbackState ? isRunTerminal(playbackState) : (executionTerminal ?? true)}
            />
          </div>
        )}

        {/* Re-drive dialog — on Re-run, open the new run live on this canvas. */}
        <RedriveDialog
          execution={execution ?? null}
          isOpen={redriveOpen}
          onClose={() => setRedriveOpen(false)}
          onRedriven={(_mode, newExecutionId) => {
            if (newExecutionId) {
              navigate({
                to: '/workflows/canvas/$pipelineId',
                params: { pipelineId: execution!.pipelineId },
                search: { executionId: newExecutionId, live: true },
              });
            }
          }}
        />

        {/* Abort a running execution from the canvas; updates live. */}
        <AbortDialog
          execution={execution ?? null}
          isOpen={abortOpen}
          onClose={() => setAbortOpen(false)}
        />
      </div>
    </CanvasExecutionContext.Provider>
  );
}
