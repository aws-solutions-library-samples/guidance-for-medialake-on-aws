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
import { parseDynamicOutputSpec, recomputeDynamicOutputs } from '../utils/dynamicOutputs';
import { deserializePipeline } from '../services/pipelineSerializer';
import {
  buildWaveGroupBoxes,
  chromeForMode,
  rootFailureStepName,
  toCanvasNodeStatus,
  waveStatusCounts,
  type WaveStatusCounts,
} from '../utils/canvasExecutionModel';
import { EDITOR_LAYOUT_OPTIONS, getLayoutedElements } from '../utils/autoLayout';
import { useLeftMenuSidebarWidth } from '@/features/layout';
import { useAgentDockVisible } from '@/features/chat/dock';
import { CanvasControls } from './CanvasControls';
import { styleEdges, type StyleableNode } from '../utils/edgeStyling';
import { useNodes } from '../api/nodeHooks';
import {
  useExecution,
  useExecutionSnapshot,
  useExecutionTimeline,
  RedriveDialog,
  AbortDialog,
  PipelineRunsDock,
  StatusPill,
  isRunTerminal,
} from '@/features/pipelines';
import {
  usePlaybackState,
  usePlaybackEvents,
  flattenPlaybackEvents,
} from '@/features/pipelines/api/playback';
import { useBranchesTaken } from '@/features/pipelines/api/executions';
import {
  branchLabelFor,
  formatRunTimestamp,
  stepMetaFromConfiguration,
} from '@/features/pipelines/components/runStepModel';
import { useAssetTitles } from '@/features/entities/api/assetTitles';
import { PlaybackClockBar } from './PlaybackClockBar';
import { RunLegend } from './RunLegend';
import { useAdjacentRuns } from '../api/adjacentRunsHook';
import {
  playbackGate,
  clockBounds,
  deriveStatusesAt,
  type PlaybackGate,
} from '../utils/playbackClockModel';
import { mapProcessorEdges, type ConnectivityNode } from '../utils/graphConnectivity';
import {
  fanOutSummaries,
  fanOutTotal,
  fanOutChipLabel,
  fanOutChipTitle,
} from '../utils/fanOutModel';
import { Spinner, Button } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import {
  AlertCircle,
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  History,
  RefreshCw,
  XCircle,
} from 'lucide-react';
import { Link, useNavigate } from '@tanstack/react-router';
import { usePipelinePermissions } from '@/authorization/hooks/usePipelinePermissions';
import { useI18n } from '@/i18n';
import { formatElapsed } from '@/shared/utils/format';
import type { NodeData } from '../types';
import type {
  PipelineConfiguration,
  NodeStatus as ExecNodeStatus,
} from '@/features/pipelines/types';

const nodeTypes = { aiNode: AINode, waveGroup: WaveGroupNode };

/**
 * How far above the page bottom the canvas's bottom controls sit while the
 * assistant box shows: the box's own 1rem offset, its height with one line of
 * text, and a gap.
 */
const DOCK_CLEARANCE = '6rem';

/** How far out the run view zooms, so "fit" can show a whole wide pipeline. */
const REPLAY_MIN_ZOOM = 0.2;

/** Width of the open step panel plus its margin, kept clear when fitting. */
const STEP_PANEL_CLEARANCE = '512px';

/** A step the run never reached: drawn faded, with the edges that lead to it. */
const NOT_RUN_OPACITY = 0.45;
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
          memberIds: box.memberIds,
          width: box.width,
          height: box.height,
        } satisfies WaveGroupNodeData,
      }) as Node
  );
}

/** A step's duration for display, or `undefined` when it has none. */
function durationLabel(ms: number | undefined): string | undefined {
  return formatElapsed(ms) || undefined;
}

/** True when two wave rollups carry the same counts. */
function sameCounts(a: WaveStatusCounts | undefined, b: WaveStatusCounts): boolean {
  return !!a && a.failed === b.failed && a.timedOut === b.timedOut && a.aborted === b.aborted;
}

/**
 * Roll each wave container's member outcomes up onto the container, so the box
 * reads "1 failed · 2 stopped" instead of leaving the reader to count red
 * borders. Identity-preserving: a wave whose counts did not change keeps its
 * node object, for the same reason the status overlay does.
 */
function withWaveRollups(nodes: Node[]): Node[] {
  const statusById = new Map(
    nodes.map((n) => [n.id, (n.data as Record<string, unknown>).status as string | undefined])
  );
  return nodes.map((node) => {
    if (node.type !== 'waveGroup') return node;
    const data = node.data as WaveGroupNodeData;
    const counts = waveStatusCounts(data.memberIds.map((id) => statusById.get(id)));
    if (sameCounts(data.counts, counts)) return node;
    return { ...node, data: { ...data, counts } };
  });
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
  //
  // `minZoom` matches the canvas's own floor (REPLAY_MIN_ZOOM). At React Flow's
  // default 0.5 a pipeline wider than two screens could not be fitted at all:
  // "fit" stopped at half size, the first node went under the lane and the last
  // ran off the right edge.
  const fitViewOptions = useMemo<FitViewOptions>(
    () => ({
      minZoom: REPLAY_MIN_ZOOM,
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
  // The run record polls until the run ends, and that record — not the link
  // that opened this view — decides whether the run is live. A run opened from
  // the runs drawer carries no `live` flag, so its steps never advanced; a stale
  // `live=true` link to a finished run polled forever.
  const { data: execution } = useExecution(executionId, {
    refetchInterval: (query) =>
      query.state.data && !isRunTerminal(query.state.data) ? 3000 : false,
  });
  const isLive = execution ? !isRunTerminal(execution) : live;
  const { data: timeline = [], refetch: refetchTimeline } = useExecutionTimeline(
    executionId,
    isLive
  );
  // The step rows settle slightly AFTER the run record turns terminal: the
  // terminal fill is what rewrites a stopped sibling from `running` to
  // `aborted`. Polling stops the moment the run ends, so without these two
  // late reads a watched run could freeze with its stopped branches still
  // showing "running".
  const wasLiveRef = useRef(false);
  useEffect(() => {
    if (isLive) {
      wasLiveRef.current = true;
      return;
    }
    if (!wasLiveRef.current) return;
    wasLiveRef.current = false;
    const timers = [3000, 10000].map((ms) => setTimeout(() => void refetchTimeline(), ms));
    return () => timers.forEach(clearTimeout);
  }, [isLive, refetchTimeline]);
  const { data: nodeCatalog, isLoading: catalogLoading } = useNodes();
  // The node whose panel is open. The panel's contents are DERIVED from it on
  // every render, not captured at click time, so a step watched while the run
  // is live shows its status and timing as they change.
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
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

  // Recorded-time playback. There is no separate mode: a finished run always
  // shows the time bar, and the clock derives node states from the canonical
  // event timeline, so the canvas renders only what was recorded.
  //
  // The recorded events are heavy (every page of the run's timeline), so they are
  // fetched on FIRST USE — the first press of Play or drag of the slider — and not
  // when the page opens. `engaged` is that first use. The small state document
  // (start, end, coverage) is always read: it is what bounds the bar.
  const [engaged, setEngaged] = useState(false);
  // A Play press that had to wait for the recording starts it on arrival.
  const [autoPlay, setAutoPlay] = useState(false);
  const [clockPosition, setClockPosition] = useState<number | null>(null);
  const { data: playbackState } = usePlaybackState(executionId, isLive);
  const eventsQuery = usePlaybackEvents(engaged ? executionId : undefined, {
    pageSize: 1000,
    live: isLive && engaged,
  });
  // Drain every page — the clock needs the whole recorded interval.
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = eventsQuery;
  useEffect(() => {
    if (engaged && hasNextPage && !isFetchingNextPage) void fetchNextPage();
  }, [engaged, hasNextPage, isFetchingNextPage, fetchNextPage]);
  const playbackEvents = useMemo(() => flattenPlaybackEvents(eventsQuery.data), [eventsQuery.data]);
  // The execution record's view of the run covers events-without-state.
  const executionTerminal = execution ? isRunTerminal(execution) : undefined;
  // Known to be finished: only then does "no step row" mean "never ran".
  const runIsOver = executionTerminal === true;
  const bounds = useMemo(
    () => clockBounds(playbackState, playbackEvents),
    [playbackState, playbackEvents]
  );
  const runEnded = playbackState ? isRunTerminal(playbackState) : executionTerminal;
  // Until the recording is requested there are no events to decide from, so the
  // bar is offered on the run's own state: a finished run with known bounds can
  // be scrubbed, a running one shows the live marker.
  const gate: PlaybackGate = engaged
    ? playbackGate({
        state: playbackState,
        eventCount: playbackEvents.length,
        eventsLoading: eventsQuery.isPending,
        eventsError: eventsQuery.isError,
        runTerminal: executionTerminal,
      })
    : runEnded === false
      ? 'live_tail'
      : runEnded && bounds
        ? 'scrub'
        : 'unavailable';
  // Landing on the verified end (the run's final recorded frame) is what makes
  // the unengaged bar and the final statuses agree.
  const positionMs = clockPosition ?? bounds?.endMs ?? 0;
  const clockActive = engaged && gate === 'scrub' && bounds !== null;
  const clockStatuses = useMemo(
    () => (clockActive ? deriveStatusesAt(playbackEvents, positionMs) : null),
    [clockActive, playbackEvents, positionMs]
  );
  const [runsOpen, setRunsOpen] = useState(false);
  // The app's "Ask the assistant" box is fixed at the bottom centre of the page.
  // While it shows, the canvas's bottom controls (the time bar, its loading and
  // error notes, the legend) sit above it; otherwise the box covers the time
  // bar's play, slider and speed controls (seen on a deployed stack).
  const dockVisible = useAgentDockVisible();
  const bottomControls: CSSProperties | undefined = dockVisible
    ? { bottom: DOCK_CLEARANCE }
    : undefined;
  // The runs either side of this one, for the run bar's older / newer buttons.
  const adjacent = useAdjacentRuns(execution?.pipelineId, executionId);
  const openRun = useCallback(
    (runId: string) => {
      if (!execution) return;
      // `live` is not passed: the run record decides it (see `isLive`).
      void navigate({
        to: '/workflows/canvas/$pipelineId',
        params: { pipelineId: execution.pipelineId },
        search: { executionId: runId },
      });
    },
    [navigate, execution]
  );

  const chrome = chromeForMode('replay');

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

  // The step this run failed AT, as opposed to the steps that were only stopped
  // because of it. Drives the "Failed here" tag and the jump-to-failure action.
  const rootFailure = useMemo(
    () => rootFailureStepName(timeline, execution?.failedStateName),
    [timeline, execution?.failedStateName]
  );

  // Which way each conditional step sent the run. The step row does not record
  // it, so it is read from the branch step's own output (one small read per
  // conditional step, shared with the step panel's cache).
  const stepMeta = useMemo(
    () => stepMetaFromConfiguration(snapshot?.configuration),
    [snapshot?.configuration]
  );
  const branchStepNames = useMemo(
    () =>
      timeline
        .filter((step) => (stepMeta.get(step.stepName)?.branches.length ?? 0) > 0)
        .map((step) => step.stepName),
    [timeline, stepMeta]
  );
  const branchesTaken = useBranchesTaken(execution?.pipelineId, executionId, branchStepNames);

  // The file this run worked on, for the run bar. New runs carry its name; an
  // older run's input asset is read once for its title.
  const inputAssetId = execution?.inputSubjects?.[0]?.assetId ?? execution?.involvedAssets?.[0];
  const assetTitles = useAssetTitles(
    execution && !execution.subjectName && inputAssetId ? [inputAssetId] : []
  );
  const fileName = execution?.subjectName ?? (inputAssetId ? assetTitles[inputAssetId] : undefined);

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
      live: isLive,
      stepFor: (instanceId, alias) =>
        byInstance.get(instanceId) ?? (alias ? stepByAlias.get(alias) : undefined),
    };
  }, [replayPipelineId, executionId, isLive, timeline, stepByAlias]);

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

    // Display name of the failing step, for the "stopped because … failed"
    // tooltip on the siblings it took down.
    const rootFailureLabel = rootFailure
      ? (((
          baseNodes.find((n) => ((n.data as Record<string, unknown>).alias ?? n.id) === rootFailure)
            ?.data as Record<string, unknown> | undefined
        )?.label as string | undefined) ?? rootFailure)
      : undefined;

    const enriched = baseNodes.map((node) => {
      const data = node.data as Partial<NodeData> & Record<string, unknown>;
      const alias = (data.alias as string | undefined) ?? node.id;
      const step = resolveStep(alias, node.id);
      // Final (end-of-run) status; the clock overlay is applied in the
      // identity-preserving pass below, never here.
      const status = toCanvasNodeStatus(step?.status);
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
        // Handles the node generates from its own settings (a conditional
        // branch's `branch_{id}` outputs). They are drawn from the dynamic spec
        // below, under their labels, so an edge that names one must not also add
        // it as a recorded handle — that drew every branch twice and made the
        // node tall enough to cover its neighbour.
        const dynamicSpec = parseDynamicOutputSpec(conns?.dynamic_outputs ?? conns?.dynamicOutputs);
        const generatedIds = new Set(
          dynamicSpec?.enabled
            ? recomputeDynamicOutputs(
                dynamicSpec,
                (data.fieldValues as Record<string, unknown> | undefined) ??
                  (data.configuration as Record<string, unknown> | undefined) ??
                  {}
              ).map((o) => o.id)
            : []
        );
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
            baseEdges
              .filter((e) => e.source === node.id)
              .map((e) => e.sourceHandle)
              .filter((handle) => !handle || !generatedIds.has(handle)),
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

      // A step the finished run never reached (the branch not taken, everything
      // after a failure) is faded, so the path the run DID take reads at a
      // glance. Not while the run is live — there "no step yet" means pending —
      // and never the trigger, which starts the run and has no step row.
      const notRun = runIsOver && step === undefined && data.category !== 'trigger';

      return {
        ...node,
        draggable: false,
        connectable: false,
        ...(notRun ? { style: { opacity: NOT_RUN_OPACITY } } : {}),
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
            rootFailure: rootFailure !== undefined && step?.stepName === rootFailure,
            stoppedBy: step?.status === 'aborted' ? rootFailureLabel : undefined,
          },
          __replayNotRun: notRun,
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
    // Per node id: the output a conditional step left by, and the steps the run
    // never reached — both read by the edge pass at the end.
    const takenByNodeId = new Map<string, string>();
    const notRunIds = new Set<string>();
    for (const node of organized) {
      const nodeData = node.data as Record<string, unknown>;
      const taken = branchesTaken.get(aliasById.get(node.id) ?? node.id);
      if (taken) takenByNodeId.set(node.id, taken);
      if (nodeData.__replayNotRun) notRunIds.add(node.id);
    }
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
      // Rolled up from the FINAL statuses here; the clock pass below re-rolls
      // them for the instant being shown.
      nodes: withWaveRollups([...waveGroups, ...organized]),
      // Same data-type edge colouring as the editor, so a lane looks the same
      // in a recording as it does while authoring. No selection emphasis here:
      // replay is read-only and the clock already carries the attention.
      edges: styleEdges(
        organized as unknown as StyleableNode[],
        [...readOnlyEdges, ...processorLinks] as Edge[]
      ).map((edge) => {
        // The route the run took out of a conditional step: its edge is drawn
        // heavier, the branches it did not take recede. Then anything touching a
        // step that never ran recedes with that step.
        const taken = takenByNodeId.get(edge.source);
        if (taken !== undefined) {
          const isTaken = edge.sourceHandle === taken;
          return {
            ...edge,
            style: {
              ...edge.style,
              ...(isTaken ? { strokeWidth: 3 } : { opacity: NOT_RUN_OPACITY }),
            },
            data: { ...(edge.data ?? {}), branchTaken: isTaken },
          };
        }
        if (notRunIds.has(edge.source) || notRunIds.has(edge.target)) {
          return { ...edge, style: { ...edge.style, opacity: NOT_RUN_OPACITY } };
        }
        return edge;
      }),
    };
  }, [
    snapshot,
    resolveStep,
    nodeCatalog,
    timeline,
    fanOutTotals,
    rootFailure,
    runIsOver,
    branchesTaken,
    t,
  ]);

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
    const overlaid = structuralNodes.map((node) => {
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
    // With the clock active a wave's rollup is the truth at that instant, not
    // the final tally: a wave must not read "1 failed" before the failure.
    return statusSignature === null ? overlaid : withWaveRollups(overlaid);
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

  // The branch a conditional step took, in the author's words.
  const branchTakenLabel = useCallback(
    (alias: string): string | undefined => {
      const handle = branchesTaken.get(alias);
      if (!handle) return undefined;
      return handle === 'default'
        ? t('CANVAS.EXECUTION.BRANCH_DEFAULT')
        : branchLabelFor(stepMeta.get(alias), handle);
    },
    [branchesTaken, stepMeta, t]
  );

  // The panel contents for one node and its recorded step. One builder for a
  // click and for the deep link, so the two can never show different things.
  const buildDetail = useCallback(
    (
      data: Record<string, unknown>,
      alias: string,
      step: (typeof timeline)[number] | undefined
    ): ReplayNodeDetailData => ({
      label: (data.label as string) ?? alias,
      typeVersion: (data.__replayTypeVersion as string) ?? alias,
      status: step?.status as ExecNodeStatus | undefined,
      startTime: step?.startTime,
      endTime: step?.endTime,
      durationLabel: durationLabel(step?.durationMs),
      assetIds,
      // Step identity, so the panel can mount the shared inspector. Only present
      // when this node actually ran (`step` resolved) and the run's pipeline is
      // known — a node with no step row has no evidence to show.
      pipelineId: step && replayPipelineId ? replayPipelineId : undefined,
      executionId: step ? executionId : undefined,
      stepName: step?.stepName,
      attempt: step?.attempt,
      attemptCount: step?.attemptCount,
      step,
      stoppedBy: (data.replayMeta as NodeData['replayMeta'])?.stoppedBy,
      branchTaken: branchTakenLabel(alias),
    }),
    [assetIds, replayPipelineId, executionId, branchTakenLabel]
  );

  // Deep link (`?step=…`): the panel contents for the step the URL named.
  // DERIVED during render rather than pushed into state from an effect — the
  // timeline arrives asynchronously, so an effect would setState on load and
  // cascade an extra render. Stays null until the step row and the run's pipeline
  // are both known, and null for a step name absent from this run, so a stale or
  // hand-edited link opens nothing instead of an empty panel.
  const deepLinkDetail = useMemo<ReplayNodeDetailData | null>(() => {
    if (!initialStepName || !replayPipelineId) return null;
    const step = stepByAlias.get(initialStepName);
    if (!step) return null;
    const node = nodes.find(
      (n) => (n.data as Record<string, unknown>).__replayAlias === initialStepName
    );
    return buildDetail((node?.data ?? {}) as Record<string, unknown>, initialStepName, step);
  }, [initialStepName, stepByAlias, nodes, replayPipelineId, buildDetail]);

  const detail = useMemo<ReplayNodeDetailData | null>(() => {
    const node = selectedNodeId ? nodes.find((n) => n.id === selectedNodeId) : undefined;
    if (!node) return null;
    const data = node.data as Record<string, unknown>;
    const alias = (data.__replayAlias as string) ?? node.id;
    // Same lookup the node's own status uses, so a map processor (recorded
    // under the map's compiled step name) opens its evidence too.
    return buildDetail(data, alias, resolveStep(alias, node.id));
  }, [selectedNodeId, nodes, buildDetail, resolveStep]);

  // A node the user clicked always wins over the link; once the panel has been
  // dismissed the link is spent, so it does not spring back open.
  const activeDetail = detail ?? (deepLinkDismissed ? null : deepLinkDetail);

  // What the Fit button fits into: the same region as the first fit, less the
  // step panel when it is open (it covers the right third of the canvas).
  const panelOpen = activeDetail !== null;
  const controlFitOptions = useMemo<FitViewOptions>(
    () => ({
      ...fitViewOptions,
      padding: {
        left: `${sidebarWidth + 32}px`,
        top: '88px',
        right: panelOpen ? STEP_PANEL_CLEARANCE : '32px',
        bottom: '112px',
      },
    }),
    [fitViewOptions, sidebarWidth, panelOpen]
  );

  // Keep the address in step with the panel, so "this step's logs" can be shared
  // as a link. `replace`, because clicking through nodes is not history.
  const syncLink = useCallback(
    (step: string | undefined, tab: string | undefined) => {
      if (!replayPipelineId) return;
      void navigate({
        to: '/workflows/canvas/$pipelineId',
        params: { pipelineId: replayPipelineId },
        search: { executionId, step, tab },
        replace: true,
      });
    },
    [navigate, replayPipelineId, executionId]
  );

  // Open the step panel for a node.
  const openNodeDetail = useCallback(
    (node: Node) => {
      setSelectedNodeId(node.id);
      const data = node.data as Record<string, unknown>;
      const alias = (data.__replayAlias as string) ?? node.id;
      // The tab is kept: the panel carries the reader's last tab to the next node.
      syncLink(resolveStep(alias, node.id)?.stepName, initialTab);
    },
    [resolveStep, syncLink, initialTab]
  );

  // Go to another step by its recorded name (an Upstream link in the panel).
  const selectStep = useCallback(
    (stepName: string) => {
      const node = nodes.find(
        (n) => (n.data as Record<string, unknown>).__replayAlias === stepName
      );
      if (!node) return;
      void fitView({ nodes: [{ id: node.id }], duration: 300, maxZoom: 1.25, padding: 1 });
      openNodeDetail(node);
    },
    [nodes, fitView, openNodeDetail]
  );

  const onNodeClick: NodeMouseHandler = useCallback(
    (_e, node) => {
      // Wave containers are decorative; only real steps have a drawer.
      if (node.type === 'waveGroup') return;
      openNodeDetail(node);
    },
    [openNodeDetail]
  );

  // The node this run failed at, for the "Go to failed step" action.
  const rootFailureNode = useMemo(
    () => nodes.find((n) => (n.data as Partial<NodeData>).replayMeta?.rootFailure),
    [nodes]
  );
  const goToFailedStep = useCallback(() => {
    if (!rootFailureNode) return;
    void fitView({ nodes: [{ id: rootFailureNode.id }], duration: 300, maxZoom: 1.25, padding: 1 });
    openNodeDetail(rootFailureNode);
  }, [rootFailureNode, fitView, openNodeDetail]);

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
        {/* One row across the top: the run bar on the left, the run actions on
            the right. Two separately positioned boxes overlapped once the bar
            grew (a duration, a long name): the newer-run arrow went under "Go to
            failed step". In one row the bar wraps instead. */}
        {execution && (
          <div
            className="pointer-events-none absolute top-3 right-3 z-20 flex items-start justify-between gap-3"
            style={{ left: 'var(--wf-nav-offset)' }}
            data-testid="run-top-row"
          >
            {/* The run at a glance: how it ended, which version ran, when and for
            how long, and the way back. The canvas used to say only "Replay". */}
            <div
              className={[
                surfaceClasses('raised', { rounded: 'lg' }),
                'pointer-events-auto flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5 text-sm',
              ].join(' ')}
              role="status"
              data-testid="run-bar"
            >
              <Link
                to="/workflows/canvas/$pipelineId"
                params={{ pipelineId: execution.pipelineId }}
                className="inline-flex items-center gap-1 text-xs text-text-secondary hover:text-text"
                data-testid="run-bar-back"
              >
                <ArrowLeft size={13} aria-hidden="true" />
                {t('CANVAS.EXECUTION.BACK_TO_EDITOR')}
              </Link>
              <StatusPill status={execution.status} />
              <span className="min-w-0 truncate font-medium text-text">
                {execution.pipelineName}
              </span>
              {snapshot?.pipelineVersion != null && (
                <span className="text-text-secondary">
                  {t('PIPELINES.EXECUTIONS.TABLE.VERSION_VALUE', {
                    version: snapshot.pipelineVersion,
                  })}
                </span>
              )}
              {/* The file the run worked on: without it, two runs of one pipeline
                  differ on this bar only by their start time. */}
              {fileName && (
                <span
                  className="min-w-0 max-w-[16rem] truncate text-text"
                  title={fileName}
                  data-testid="run-bar-file"
                >
                  {fileName}
                </span>
              )}
              {execution.startTime && (
                <span className="text-text-secondary">
                  {formatRunTimestamp(execution.startTime)}
                </span>
              )}
              {execution.durationSeconds != null && (
                <span className="font-mono text-xs text-text-secondary">
                  {formatElapsed(execution.durationSeconds * 1000)}
                </span>
              )}
              {/* Walk the pipeline's runs without going back to the list. Shown only
                for a neighbour that exists; "older" is the one a failure hunt wants. */}
              {(adjacent.older || adjacent.newer) && (
                <span className="inline-flex items-center gap-0.5" data-testid="run-neighbours">
                  <Button
                    size="sm"
                    variant="ghost"
                    isDisabled={!adjacent.older}
                    onPress={() => adjacent.older && openRun(adjacent.older.executionId)}
                    aria-label={t('CANVAS.EXECUTION.OLDER_RUN')}
                    data-testid="run-older"
                  >
                    <ChevronLeft size={15} aria-hidden="true" />
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    isDisabled={!adjacent.newer}
                    onPress={() => adjacent.newer && openRun(adjacent.newer.executionId)}
                    aria-label={t('CANVAS.EXECUTION.NEWER_RUN')}
                    data-testid="run-newer"
                  >
                    <ChevronRight size={15} aria-hidden="true" />
                  </Button>
                </span>
              )}
              {snapshot && !snapshot.isAsRan && (
                <span className="text-wf-status-warning">
                  {t('CANVAS.EXECUTION.CURRENT_DEF_FALLBACK')}
                </span>
              )}
            </div>

            {/* Canvas re-drive / abort actions. Re-drive on terminal
          runs, Abort on a running run — the same dialogs used in the list. */}
            {/* On the same raised surface as the run bar: as bare outline buttons
                they were see-through, and a node passing underneath showed
                through their labels. */}
            <div
              className={[
                surfaceClasses('raised', { rounded: 'lg' }),
                'pointer-events-auto flex shrink-0 items-center gap-2 px-2 py-1.5',
              ].join(' ')}
              data-testid="run-actions"
            >
              {/* Straight to the step that failed: in a failed Parallel it is one
                red node among several stopped ones. */}
              {rootFailureNode && (
                <Button
                  size="sm"
                  variant="outline"
                  onPress={goToFailedStep}
                  data-testid="go-to-failed-step"
                >
                  <AlertCircle size={15} aria-hidden="true" />
                  {t('CANVAS.EXECUTION.JUMP_TO_FAILED')}
                </Button>
              )}
              <Button
                size="sm"
                variant="outline"
                onPress={() => setRunsOpen(true)}
                data-testid="open-runs"
              >
                <History size={15} aria-hidden="true" />
                {t('CANVAS.EXECUTION.RUNS')}
              </Button>
              <Link
                to="/workflows/executions"
                search={{ executionId: execution.executionId }}
                className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1 text-xs text-text-secondary transition-colors hover:bg-surface-bg-hover hover:text-text"
                data-testid="open-run-page"
              >
                <ExternalLink size={13} aria-hidden="true" />
                {t('CANVAS.EXECUTION.RUN_PAGE')}
              </Link>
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
          minZoom={REPLAY_MIN_ZOOM}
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
            // This view's own insets, and room for the step panel when it is open,
            // so the Fit button never tucks nodes behind it.
            fitOptions={controlFitOptions}
            className="absolute z-10"
            style={{
              left: 'var(--wf-nav-offset)',
              bottom: 'calc(var(--wf-minimap-height) + 2px)',
            }}
          />
        </ReactFlow>

        {/* A solid backing for the navigation rail and its lane. The canvas is
            `fixed inset-0`, so it runs under them, and they have no fill of their
            own: nodes and edges showed straight through the menu. Above the graph,
            below the rail (z-20) and everything this view positions itself. */}
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-y-0 left-0 z-10 border-r border-[var(--surface-border)] bg-background"
          style={{ width: sidebarWidth }}
          data-testid="canvas-nav-backing"
        />

        {/* Node-click step detail: version, timing, playable assets. */}
        <ReplayNodeDetail
          detail={activeDetail}
          onClose={() => {
            setSelectedNodeId(null);
            setDeepLinkDismissed(true);
            syncLink(undefined, undefined);
          }}
          defaultTab={initialTab}
          onTabChange={(tabId) => syncLink(activeDetail?.stepName, tabId)}
          onSelectStep={selectStep}
        />

        {/* Recorded-time transport: scrub/play once the run has ended
            (coverage badge says how complete the recording is); a labeled live
            overlay while the run is still recording. */}
        {engaged && eventsQuery.isError && (
          <div
            className={[
              'absolute bottom-3 left-1/2 z-20 -translate-x-1/2',
              surfaceClasses('raised', { rounded: 'md' }),
              'flex items-center gap-3 px-3 py-1.5',
            ].join(' ')}
            style={bottomControls}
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
        {/* Waiting for the recording the first press asked for. */}
        {engaged && eventsQuery.isPending && !eventsQuery.isError && (
          <div
            className={[
              'absolute bottom-3 left-1/2 z-20 -translate-x-1/2',
              surfaceClasses('raised', { rounded: 'md' }),
              'flex items-center gap-2 px-3 py-1.5',
            ].join(' ')}
            style={bottomControls}
            role="status"
            data-testid="playback-loading"
          >
            <Spinner size="sm" />
            <span className="text-xs text-text-secondary">
              {t('PIPELINES.PLAYBACK.CLOCK.LOADING')}
            </span>
          </div>
        )}
        {!(engaged && (eventsQuery.isPending || eventsQuery.isError)) && (
          <div
            className="absolute bottom-3 left-1/2 z-20 -translate-x-1/2"
            style={bottomControls}
            data-testid="canvas-transport"
          >
            <PlaybackClockBar
              gate={gate}
              bounds={bounds}
              positionMs={positionMs}
              onPositionChange={setClockPosition}
              playback={playbackState?.playback}
              terminal={playbackState ? isRunTerminal(playbackState) : (executionTerminal ?? true)}
              engaged={engaged}
              onEngage={({ play }) => {
                setEngaged(true);
                if (play) setAutoPlay(true);
              }}
              autoPlay={autoPlay}
              // The request is spent once the bar it was meant for has started.
              onAutoPlayStarted={() => setAutoPlay(false)}
            />
          </div>
        )}

        {/* What the unusual outcomes on this run mean. Absent for a clean run. */}
        <RunLegend statuses={timeline.map((step) => step.status)} style={bottomControls} />

        {/* The runs of this pipeline: pick another one without leaving the view. */}
        {execution && (
          <PipelineRunsDock
            pipelineId={execution.pipelineId}
            // Test runs are listed only when the run being viewed is one.
            defaultIncludeTest={execution.isTest === true}
            isOpen={runsOpen}
            onClose={() => setRunsOpen(false)}
          />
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
