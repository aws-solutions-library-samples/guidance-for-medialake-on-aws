/**
 * AINode — the slim-rail canvas node chassis.
 *
 * Direction 1 ("slim rail") per mockups/node-designs.html + addendum A4, with
 * the anatomy reworked for progressive disclosure: the authoring canvas shows
 * only what identifies and connects a node, and reference detail is disclosed on
 * selection or during a run.
 *
 * Always shown:
 * - 1px chassis border in the category colour (the whole outline carries the
 *   category identity; the earlier 3px left rail sat inside the rounded corner
 *   and never quite aligned with it)
 * - header: icon, the FULL name (wraps to two lines), status dot
 * - two-column port ledger occupying exactly the rows the handles sit on —
 *   handles are row-anchored xyflow `Handle`s, not fixed `top: 40+i*24` offsets
 * - the face params an author pinned, as compact editable chips
 *
 * Disclosed, not permanent:
 * - settings/delete actions — a hover/selection overlay in the corner, so they
 *   never compete with the title for header width
 * - `nodeType@version` identity subline — on selection (authoring), always
 *   during a run/replay where which version ran is the point
 * - run metadata (duration, reuse tag, fan-out rollup) — only during a run or
 *   replay, on its own row rather than crowding the header
 * - preview region for preview-capable nodes in test runs / replay
 *
 * Width sits in the ~180–300px band; height is fully content-driven.
 * All animation is transform/opacity/filter only (GPU-safe).
 */

import { memo, useCallback, useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  Handle,
  Position,
  useConnection,
  useReactFlow,
  useStore,
  useStoreApi,
} from '@xyflow/react';
import type { CSSProperties } from 'react';
import { Trash2, Settings, AlertTriangle, Ban, Clock, MinusCircle, XCircle } from 'lucide-react';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import type { NodeData, HandleConfig, NodeStatus } from '../types';
import { anchorRowIn, overlayStyle, type OverlayAnchor } from '../utils/overlayAnchor';
import { useCanvasDensity } from '../store/canvasPreferencesStore';
import { useNodeSaveIssues } from '../store/saveIssuesStore';
import { problemMessage } from '../utils/saveFailure';
import { StepSettingsMarker } from './StepSettingsMarker';
import { getCategoryColor } from '../config/categoryColors';
import { useWorkflowActions, useWorkflowNode } from '../store';
import { useNodeSettings } from '../context/nodeSettingsContext';
import { useNodeUpdateAvailabilityContext } from '../context/nodeUpdateAvailabilityContext';
import { useCanvasExecution } from '../context/canvasExecutionContext';
import { useNodeVersion } from '../api/nodeHooks';
import { formParameters, nodeVersionParameters } from '../api/nodeTypes';
import { useNodePreview } from '../api/previewApi';
import { previewTypeForOutputs } from '../utils/previewCapability';
import { NodeFaceParams } from './NodeFaceParams';
import { NodeUpdateBadge } from './NodeUpdateBadge';
import { NodeStateBadge } from './NodeStateBadge';
import { isFaceField } from '../utils/faceFields';
import { NodeOutputPreview, type PreviewType } from './NodeOutputPreview';
import { PortHoverCard } from './PortHoverCard';
import {
  KIND_COLORS,
  KIND_ICONS,
  explainPorts,
  primaryKind,
  toPort,
  type PortDescriptor,
} from '../config/handleKinds';

/** The type tag a port row shows: its shape, else its kind; none for a port of any kind. */
function portTag(port: PortDescriptor, kind: string): string | null {
  const tag = port.shape ?? kind;
  return tag && tag !== 'any' ? tag : null;
}

// Status treatment — border + header dot (GPU-safe: opacity animation only)

/**
 * Status treatment — border + header dot (GPU-safe: opacity animation only).
 *
 * `idle` is the state of EVERY node on the authoring canvas, so spending a 2px
 * coloured border on it meant the heaviest visual signal on the graph carried no
 * information. Idle is now a plain 1px neutral border; a status ring appears only
 * when a run has actually produced a status, which is what makes it legible.
 */
const statusBorders: Record<NodeStatus, string> = {
  // idle carries no class: the border colour is the node's category accent,
  // set inline below, so status colours (which ARE classes) win when present.
  idle: '',
  running: 'border-wf-status-running ring-2 ring-[var(--wf-status-running-ring)]',
  success: 'border-wf-status-success ring-1 ring-wf-status-success',
  error: 'border-wf-status-error ring-1 ring-[var(--wf-status-error-ring)]',
  // Stopped and skipped are NOT failures, so neither gets a ring or a status
  // colour: a dashed neutral border says "this did not finish" without competing
  // with the red of the step that actually failed.
  aborted: 'border-dashed border-wf-text-muted',
  timed_out: 'border-wf-status-warning ring-1 ring-wf-status-warning',
  skipped: 'border-dashed border-wf-status-idle',
};

const statusDotColors: Record<NodeStatus, string> = {
  idle: 'bg-[var(--surface-border)]',
  running: 'bg-[var(--wf-status-running-bg)]',
  success: 'bg-[var(--wf-status-success-bg)]',
  error: 'bg-[var(--wf-status-error-bg)]',
  aborted: 'bg-wf-text-muted',
  timed_out: 'bg-wf-status-warning',
  skipped: 'bg-[var(--surface-border)]',
};

/**
 * The outcome tag a node shows during a run, for every outcome that is not a
 * plain success. Icon + text, never colour alone. Only a failure or a timeout
 * takes a status colour; stopped and skipped stay muted.
 */
const OUTCOME_TAGS: Partial<
  Record<NodeStatus, { Icon: typeof Ban; labelKey: string; className: string }>
> = {
  error: {
    Icon: XCircle,
    labelKey: 'PIPELINES.EXECUTIONS.STATUS.FAILED',
    className: 'border-wf-status-error text-wf-status-error',
  },
  timed_out: {
    Icon: Clock,
    labelKey: 'PIPELINES.EXECUTIONS.STATUS.TIMED_OUT',
    className: 'border-wf-status-warning text-wf-status-warning',
  },
  aborted: {
    Icon: Ban,
    labelKey: 'CANVAS.EXECUTION.STOPPED',
    className: 'border-dashed border-wf-text-muted text-wf-text-muted',
  },
  skipped: {
    Icon: MinusCircle,
    labelKey: 'PIPELINES.EXECUTIONS.STATUS.SKIPPED',
    className: 'border-dashed border-wf-text-muted text-wf-text-muted',
  },
};

interface AINodeProps {
  id: string;
  data: NodeData;
  selected?: boolean;
}

export const AINode = memo(({ id, data, selected }: AINodeProps) => {
  const { config, fieldValues, status, dynamicOutputs, label } = data;
  const { updateNodeData } = useWorkflowActions();
  // Canvas-wide density. `compact` drops the identity subline, the preview
  // region and the pinned parameter chips — the parts that make a face tall —
  // and keeps the header and ports, which are what an edge and the eye need.
  // A running/replayed node keeps its identity line regardless: during a run,
  // knowing exactly which version ran IS the point.
  const compact = useCanvasDensity() === 'compact';
  // Problems the last failed save reported for THIS node. Rendered as a danger
  // ring plus a warning in the header that lists them, so the user finds the node
  // the toast is talking about instead of hunting for an alias.
  const saveIssues = useNodeSaveIssues(id);
  const { t } = useI18n('workflows');
  const { deleteElements } = useReactFlow();
  const execution = useCanvasExecution();

  const accentColor = getCategoryColor(config.category as string);
  const store = useStoreApi();

  /**
   * Select this node exclusively. The action buttons and the face chips carry
   * `nodrag` so React Flow's drag handler — which is where a plain click
   * selects a node — ignores them, and they stop propagation so the click
   * does not reach the node wrapper either. Without this, pressing the gear
   * left the PREVIOUS node highlighted while the settings for THIS one opened.
   */
  const selectSelf = useCallback(() => {
    store.getState().addSelectedNodes([id]);
  }, [store, id]);

  /** Delete this node (and its connected edges) from the canvas. */
  const handleDelete = useCallback(
    (event: React.MouseEvent) => {
      event.stopPropagation();
      event.preventDefault();
      void deleteElements({ nodes: [{ id }] });
    },
    [deleteElements, id]
  );

  const { openNodeSettings } = useNodeSettings();

  const openSettings = useCallback(() => {
    // `version` may be absent on a pipeline saved before as-ran version
    // pinning; the settings modal resolves the node's latest in that case, so
    // requiring it here would keep the dialog unreachable for those graphs.
    if (data.nodeId) {
      openNodeSettings({ instanceId: id, nodeId: data.nodeId, version: data.version ?? '' });
    }
  }, [openNodeSettings, id, data.nodeId, data.version]);

  /** Open this node's settings (gear button — same target as double-click). */
  const handleOpenSettings = useCallback(
    (event: React.MouseEvent) => {
      event.stopPropagation();
      event.preventDefault();
      selectSelf();
      openSettings();
    },
    [openSettings, selectSelf]
  );

  // Inline rename of the node's display name (double-click the name to edit).
  const [isEditingName, setIsEditingName] = useState(false);
  const [draftName, setDraftName] = useState(label);

  // Keep the draft in sync when the label changes externally
  // (auto-numbering on add, reload, undo).
  useEffect(() => {
    setDraftName(label);
  }, [label]);

  const commitName = useCallback(() => {
    setIsEditingName(false);
    const trimmed = draftName.trim();
    if (trimmed && trimmed !== label) {
      updateNodeData(id, { label: trimmed });
    } else {
      setDraftName(label);
    }
  }, [draftName, label, id, updateNodeData]);

  const cancelNameEdit = useCallback(() => {
    setDraftName(label);
    setIsEditingName(false);
  }, [label]);

  // Handles on THIS node that a currently selected edge is attached to. In a
  // dense graph, selecting an edge and seeing both of its ends light up is how
  // you learn what it joins; the edge alone is one line among many.
  const litHandles = useStore(
    useCallback(
      (st) => {
        const lit: string[] = [];
        for (const e of st.edges) {
          if (!e.selected) continue;
          if (e.source === id) lit.push(`out:${e.sourceHandle ?? ''}`);
          if (e.target === id) lit.push(`in:${e.targetHandle ?? ''}`);
        }
        return lit.join('|');
      },
      [id]
    )
  );
  const isLit = (kind: 'in' | 'out', handleId: string) =>
    litHandles.split('|').includes(`${kind}:${handleId}`);

  // Same write path as the settings panel: a chip commit is
  // an updateNodeData(fieldValues) merge, identical to what the node settings panel's Save writes.
  const handleChipCommit = useCallback(
    (fieldName: string, value: unknown) => {
      updateNodeData(id, {
        fieldValues: { ...fieldValues, [fieldName]: value },
      });
    },
    [id, fieldValues, updateNodeData]
  );

  // Manifest truth for face params: the catalog version record is the
  // single source of `face: true` declarations. Cached per (nodeId, version)
  // by React Query, so N instances of one type share one fetch.
  const { data: nodeVersion } = useNodeVersion(data.nodeId ?? '', data.version ?? '');
  // Update-availability for THIS node instance (from the canvas-level bulk read;
  // undefined unless there is a nudge — an update or a deprecation, and not
  // gated out by the pipeline's template state).
  const { getNodeUpdate } = useNodeUpdateAvailabilityContext();
  const nodeUpdate = getNodeUpdate(data.nodeId ?? '', data.version ?? '');
  // Through the shared read path, so the fields that can ride on the node face are the same
  // ones the settings form renders. The `?? []` this replaces was the only reason the CANVAS
  // survived a legacy record while the settings panel crashed — it also meant a legacy node
  // could never show a parameter on its face.
  const manifestFields = formParameters(nodeVersionParameters(nodeVersion));
  // Per-instance overrides win over the manifest default, so an operator can
  // promote/demote which fields ride on the node face (ComfyUI-style widgets)
  // for this node alone.
  const hasFaceParams = manifestFields.some((f) => isFaceField(f, data.faceOverrides));

  // Convert dynamic outputs to HandleConfig format for rendering
  const dynamicHandles: HandleConfig[] = (dynamicOutputs || []).map((d) => ({
    id: d.id,
    type: 'output' as const,
    label: d.label,
    dataTypes: ['any'],
  }));
  const allOutputs: HandleConfig[] = config.dynamicOutputs
    ? [...config.outputs, ...dynamicHandles]
    : config.outputs;

  // Port ledger rows: one row per handle pair — input on the left column,
  // output on the right. Handles anchor to their own row (no dead space).
  // Ports as the contract describes them: kinds + shape + declared fields. One
  // conversion, so the glyph, the chip, the hover card and the drag check all
  // read the same descriptor (config/handleKinds).
  const inputPorts = useMemo(
    () => config.inputs.map((h) => toPort(h as unknown as Parameters<typeof toPort>[0])),
    [config.inputs]
  );
  const allOutputPorts = useMemo(
    () => allOutputs.map((h) => toPort(h as unknown as Parameters<typeof toPort>[0])),
    [allOutputs]
  );
  // Error outputs leave the main ledger: 86 of 282 shipped outputs are failure
  // paths, and drawing them identically to results made a third of every node's
  // ports look like something you would normally wire.
  const outputPorts = useMemo(
    () => allOutputPorts.filter((p) => !p.kinds.includes('error')),
    [allOutputPorts]
  );
  const errorPorts = useMemo(
    () => allOutputPorts.filter((p) => p.kinds.includes('error')),
    [allOutputPorts]
  );

  const rowCount = Math.max(inputPorts.length, outputPorts.length);
  const ledgerRows = useMemo(
    () =>
      Array.from({ length: rowCount }, (_, i) => ({
        input: inputPorts[i] as PortDescriptor | undefined,
        output: outputPorts[i] as PortDescriptor | undefined,
      })),
    [inputPorts, outputPorts, rowCount]
  );

  // The port being hovered, and the port a connection is being dragged FROM, so
  // the card can say why a target would refuse before the user finds out by
  // dropping. `null` unless the pointer is on a port.
  const [hoveredPort, setHoveredPort] = useState<{
    port: PortDescriptor;
    direction: 'input' | 'output';
    side: 'left' | 'right';
    /** Screen-space rect of the hovered row — the card is portalled to `body`. */
    anchor: OverlayAnchor;
  } | null>(null);
  const draggingFrom = useConnection((c) =>
    c.inProgress && c.fromHandle?.type === 'source'
      ? { nodeId: c.fromHandle.nodeId, handleId: c.fromHandle.id ?? '' }
      : null
  );
  // Only the connection-drag SOURCE node is read, and only while a connection is
  // being dragged. Subscribing to the whole node array here made every node on
  // the canvas re-render on every frame of any node drag (measured: 18 nodes,
  // 530 node renders for one 40-step drag).
  const dragSourceNode = useWorkflowNode(draggingFrom?.nodeId ?? null);
  const sourcePortForDrag = useMemo(() => {
    if (!draggingFrom) return null;
    const outs = (dragSourceNode?.data as NodeData | undefined)?.config?.outputs ?? [];
    const raw = outs.find((o) => o.id === draggingFrom.handleId);
    return raw ? toPort(raw as unknown as Parameters<typeof toPort>[0]) : null;
  }, [draggingFrom, dragSourceNode]);

  const previewType = useMemo(() => previewTypeForOutputs(config.outputs), [config.outputs]);
  const step = execution?.stepFor(id, data.alias as string | undefined);
  const stepDone = step?.status === 'succeeded' || step?.status === 'reused';
  const stepPending =
    !!execution?.live &&
    (step === undefined || step.status === 'pending' || step.status === 'running');
  const previewEnabled = !!execution && !!previewType && stepDone;

  const { data: preview, isLoading: previewLoading } = useNodePreview(
    execution?.pipelineId,
    execution?.executionId,
    id,
    (previewType ?? 'structured') as PreviewType,
    previewEnabled
  );

  const showPreviewRegion = !!execution && !!previewType && (stepDone || stepPending);

  // Run outcome tag — only on a run canvas (`replayMeta` is set there and
  // nowhere else), so the authoring canvas spends nothing on it.
  const outcomeTag = data.replayMeta ? OUTCOME_TAGS[status] : undefined;
  const outcomeTitle =
    status === 'aborted'
      ? data.replayMeta?.stoppedBy
        ? t('CANVAS.EXECUTION.STOPPED_BY', { step: data.replayMeta.stoppedBy })
        : t('CANVAS.EXECUTION.STOPPED_HINT')
      : undefined;

  const typeVersion =
    data.replayMeta?.typeVersion ??
    (data.version ? `${data.nodeId ?? config.type}@${data.version}` : (data.nodeId ?? config.type));

  return (
    <div
      className={clsx(
        // No overflow-hidden — handles protrude past the node edge and must
        // stay grabbable; the accent rail rounds its own corners instead.
        // Width raised from the original 160–220 band: at 220 the real,
        // descriptive names this product ships ("Copy Frames + VTT to Derived")
        // clipped on every node, and a node's NAME is not supplementary detail
        // that belongs behind a hover (NNG: never hide critical information in a
        // tooltip). Paired with the 2-line clamp on the title above.
        'group relative min-w-[180px] max-w-[300px] rounded-xl',
        'bg-[var(--surface-bg)] surface-backdrop surface-noise',
        // 1px chassis border; status/selection add their own ring rather than
        // thickening this, so weight is only spent when it means something.
        'border',
        statusBorders[status],
        selected && 'wf-node-selected',
        saveIssues.length > 0 &&
          'ring-2 ring-danger ring-offset-2 ring-offset-[var(--wf-canvas-bg)]',
        // --surface-shadow carries the per-theme shadow color (deeper in
        // dark mode) — replaces the dark:shadow-black/40 mode split.
        'shadow-lg shadow-[color:var(--surface-shadow)] transition-shadow duration-200'
      )}
      style={
        {
          // The category colour IS the chassis border when no run status
          // overrides it (freshly loaded nodes carry no status at all); the
          // selection ring and glow read the same variable.
          ...(!status || status === 'idle' ? { borderColor: accentColor } : {}),
          '--wf-sel-accent': accentColor,
        } as CSSProperties
      }
    >
      {/* Selection — an animated conic-gradient ring (category accent → theme
          primary → secondary → accent) sweeping around the chassis. Only the
          2px ring is painted (mask), so the translucent surface is untouched;
          pointer-events: none keeps the protruding handles grabbable. */}
      {selected && <div aria-hidden className="wf-node-selection-ring" />}

      {/* Actions — hover/selection overlay in the top-right corner. Kept OUT of
          the header row so the title gets the node's full width instead of
          competing with two buttons and a status dot for it. */}
      <div
        onPointerDown={selectSelf}
        className={clsx(
          'absolute right-1 top-1 z-10 flex items-center gap-0.5 rounded-md',
          'bg-[var(--surface-bg)]/90 surface-backdrop transition-opacity duration-150',
          selected ? 'opacity-100' : 'opacity-0 group-hover:opacity-100'
        )}
      >
        <button
          type="button"
          onClick={handleOpenSettings}
          aria-label={t('NODE_PANEL.TITLE')}
          title={t('NODE_PANEL.TITLE')}
          className={clsx(
            'nodrag rounded-md p-0.5 transition-colors',
            'text-wf-text-muted hover:bg-[var(--surface-bg-hover)] hover:text-wf-text-primary',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]'
          )}
        >
          <Settings className="h-3 w-3" />
        </button>
        <button
          type="button"
          onClick={handleDelete}
          aria-label={t('CANVAS.DELETE_NODE')}
          title={t('CANVAS.DELETE_NODE')}
          className={clsx(
            'nodrag rounded-md p-0.5 transition-colors',
            'text-wf-text-muted hover:bg-[var(--surface-bg-hover)] hover:text-danger',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-danger'
          )}
        >
          <Trash2 className="h-3 w-3" />
        </button>
      </div>

      {/* Header — icon + name + status. The title now owns the row. */}
      <div className="flex items-start gap-1.5 py-1.5 pl-2.5 pr-2">
        <div
          className="mt-px flex h-5 w-5 flex-shrink-0 items-center justify-center rounded"
          style={{ backgroundColor: accentColor }}
        >
          <DynamicIcon icon={config.icon} className="h-3 w-3 text-text-on-primary" />
        </div>
        {isEditingName ? (
          <input
            autoFocus
            value={draftName}
            onChange={(e) => setDraftName(e.target.value)}
            onBlur={commitName}
            onFocus={(e) => e.target.select()}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                commitName();
              } else if (e.key === 'Escape') {
                e.preventDefault();
                cancelNameEdit();
              }
            }}
            onClick={(e) => e.stopPropagation()}
            onDoubleClick={(e) => e.stopPropagation()}
            aria-label={t('CANVAS.NODE_NAME')}
            className="nodrag nopan min-w-0 flex-1 rounded border border-[var(--color-primary)] bg-wf-input-bg px-1 py-0.5 text-xs font-medium text-wf-text-primary outline-none"
          />
        ) : (
          <p
            className="min-w-0 flex-1 cursor-text overflow-hidden text-xs font-medium leading-tight text-wf-text-primary [-webkit-box-orient:vertical] [-webkit-line-clamp:2] [display:-webkit-box]"
            title={label}
            onDoubleClick={(e) => {
              e.stopPropagation();
              setIsEditingName(true);
            }}
          >
            {label}
          </p>
        )}
        {/* Update-availability nudge — before the status dot; renders only when
            this instance's node version is outdated or deprecated. */}
        <NodeUpdateBadge instanceId={id} update={nodeUpdate} />
        {/* Pipeline-state mark: the version declares state scopes. */}
        <NodeStateBadge declaration={nodeVersion?.state} />
        <StepSettingsMarker data={data} />
        {saveIssues.length > 0 && (
          <span
            role="img"
            aria-label={t('CANVAS.SAVE_ISSUES_ON_NODE', { count: saveIssues.length })}
            title={saveIssues.map((issue) => problemMessage(issue, t)).join('\n')}
            className="mt-px flex-shrink-0 text-danger"
          >
            <AlertTriangle className="h-3.5 w-3.5" aria-hidden />
          </span>
        )}
        {/* Status dot — running gets a GPU-safe ping (opacity + transform). */}
        <span className="relative mt-0.5 flex h-2 w-2 flex-shrink-0" aria-hidden>
          {status === 'running' && (
            <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-[var(--wf-status-running-bg)] opacity-75" />
          )}
          <span
            className={clsx('relative inline-flex h-2 w-2 rounded-full', statusDotColors[status])}
          />
        </span>
      </div>

      {/* Run metadata — duration, reuse and fan-out. Only meaningful during a
          run or a replay, so it is not spent on the authoring canvas. */}
      {(data.replayMeta?.durationLabel ||
        data.replayMeta?.reused ||
        data.replayMeta?.fanOutLabel ||
        outcomeTag) && (
        <div className="flex flex-wrap items-center gap-1 pb-1 pl-2.5 pr-2">
          {/* Outcome — the one tag that separates "failed here" from "stopped
              because something else failed". */}
          {outcomeTag && (
            <span
              className={clsx(
                'inline-flex items-center gap-0.5 whitespace-nowrap rounded-full border px-1.5 text-[9px] leading-4',
                outcomeTag.className
              )}
              data-testid="node-outcome-tag"
              data-outcome={data.replayMeta?.rootFailure ? 'root-failure' : status}
              title={outcomeTitle}
            >
              <outcomeTag.Icon className="h-2.5 w-2.5" aria-hidden />
              {data.replayMeta?.rootFailure
                ? t('CANVAS.EXECUTION.FAILED_HERE')
                : t(outcomeTag.labelKey)}
            </span>
          )}
          {data.replayMeta?.durationLabel && (
            <span className="whitespace-nowrap font-mono text-[9px] leading-none text-wf-text-muted">
              {data.replayMeta.durationLabel}
            </span>
          )}
          {/* Honest reuse labeling — a reused step is never
              conflated with an executed one. Text + border, never color-only. */}
          {data.replayMeta?.reused && (
            <span
              className="whitespace-nowrap rounded-full border border-wf-text-muted px-1.5 text-[9px] leading-4 text-wf-text-muted"
              data-testid="node-reused-tag"
              title={
                data.replayMeta.reusedFromExecutionId
                  ? t('PIPELINES.EXECUTIONS.DETAIL.REUSED_FROM', {
                      executionId: data.replayMeta.reusedFromExecutionId,
                    })
                  : t('PIPELINES.EXECUTIONS.STATUS.REUSED')
              }
            >
              {t('PIPELINES.EXECUTIONS.STATUS.REUSED')}
            </span>
          )}
          {/* Fan-out rollup — a map processor is ONE node that ran N times. */}
          {data.replayMeta?.fanOutLabel && (
            <span
              className="whitespace-nowrap rounded-full border border-wf-text-muted px-1.5 font-mono text-[9px] leading-4 text-wf-text-muted"
              data-testid="node-fanout-tag"
              title={data.replayMeta.fanOutTitle ?? data.replayMeta.fanOutLabel}
            >
              {data.replayMeta.fanOutLabel}
            </span>
          )}
        </div>
      )}

      {/* Identity subline — nodeType@version. Progressive
          disclosure: on the authoring canvas this is reference detail, not
          something every node should spend a line on, so it appears when the
          node is SELECTED. During a run or replay it stays pinned, where
          knowing exactly which version ran is the point. */}
      {((selected && !compact) || !!execution) && (
        <p
          className="truncate pb-1 pl-2.5 pr-2 font-mono text-[9px] leading-none text-wf-text-muted"
          title={typeVersion}
        >
          {typeVersion}
        </p>
      )}

      {/* Preview region — one component, two body states. */}
      {showPreviewRegion && !compact && (
        <div className="px-2 pb-1.5" aria-label={t('CANVAS.PREVIEW_REGION')}>
          <NodeOutputPreview
            type={(preview?.previewType ?? previewType ?? 'structured') as PreviewType}
            data={preview?.text ?? preview?.output}
            artifactUrl={preview?.url}
            isLoading={stepPending || (previewEnabled && previewLoading)}
            isUnavailable={preview?.state === 'unavailable'}
          />
        </div>
      )}

      {/* Face params as compact editable chips. */}
      {hasFaceParams && !execution && !compact && (
        // The chips are `nodrag`, so a press on one never reaches React
        // Flow's selection path; selecting here keeps "click anywhere on
        // the node selects it" true for the whole face.
        <div onPointerDown={selectSelf}>
          <NodeFaceParams
            fields={manifestFields}
            configSchema={nodeVersion?.configSchema}
            fieldValues={fieldValues}
            faceOverrides={data.faceOverrides}
            onCommit={handleChipCommit}
            onOpenSettings={openSettings}
          />
        </div>
      )}

      {/* Port ledger — typed input/output rows; handles anchored per-row. */}
      {rowCount > 0 && (
        <div className="border-t border-[var(--surface-border)] py-1">
          {ledgerRows.map(({ input, output }, i) => {
            const inKind = input ? primaryKind(input) : 'any';
            const outKind = output ? primaryKind(output) : 'any';
            const InIcon = KIND_ICONS[inKind];
            const OutIcon = KIND_ICONS[outKind];
            // During a connection drag: would THIS input refuse the dragged
            // output, and why? The same predicate the validator uses, so the
            // dimming and the reason cannot disagree.
            const rejection =
              input && sourcePortForDrag ? explainPorts(sourcePortForDrag, input) : null;
            const isIncompatible = !!rejection;
            return (
              <div
                key={input?.name ?? output?.name ?? i}
                className="relative flex h-6 items-center justify-between gap-2 pl-2.5 pr-2"
              >
                {/* Input cell: handle + glyph + label + kind chip. */}
                <div className="flex min-w-0 items-center gap-1">
                  {input && (
                    <>
                      <Handle
                        type="target"
                        position={Position.Left}
                        id={input.name}
                        className={clsx(
                          '!border-wf-handle-border transition-opacity duration-200',
                          isLit('in', input.name) && 'wf-handle-lit'
                        )}
                        style={{
                          top: '50%',
                          backgroundColor: KIND_COLORS[inKind],
                          width: 12,
                          height: 12,
                          borderWidth: 2,
                          opacity: isIncompatible ? 0.25 : 1,
                          filter: isIncompatible ? 'grayscale(80%)' : undefined,
                        }}
                      />
                      <span
                        className="flex min-w-0 items-center gap-1"
                        style={{ opacity: isIncompatible ? 0.4 : 1 }}
                        onMouseEnter={(e) =>
                          setHoveredPort({
                            port: input,
                            direction: 'input',
                            side: 'left',
                            anchor: anchorRowIn(e.currentTarget, '.react-flow__node'),
                          })
                        }
                        onMouseLeave={() => setHoveredPort(null)}
                      >
                        {/* Shape, not just colour: legible at 12px, and it survives
                            colour-blindness and both themes. */}
                        <InIcon
                          aria-hidden
                          className="h-2.5 w-2.5 flex-shrink-0"
                          style={{ color: KIND_COLORS[inKind] }}
                        />
                        <span className="truncate text-[10px] leading-none text-wf-text-secondary">
                          {input.label}
                        </span>
                        {/* The type tag says what the port carries; "any" says nothing,
                            and its width cost the name. */}
                        {portTag(input, inKind) && (
                          <span
                            className="flex-shrink-0 rounded-full px-1 font-mono text-[8px] leading-3"
                            style={{
                              backgroundColor: `color-mix(in srgb, ${KIND_COLORS[inKind]} 20%, transparent)`,
                              color: KIND_COLORS[inKind],
                            }}
                          >
                            {portTag(input, inKind)}
                          </span>
                        )}
                      </span>
                    </>
                  )}
                </div>

                {/* Output cell: kind chip + label + glyph + handle. */}
                <div className="flex min-w-0 items-center justify-end gap-1">
                  {output && (
                    <>
                      <span
                        className="flex min-w-0 items-center justify-end gap-1"
                        onMouseEnter={(e) =>
                          setHoveredPort({
                            port: output,
                            direction: 'output',
                            side: 'right',
                            anchor: anchorRowIn(e.currentTarget, '.react-flow__node'),
                          })
                        }
                        onMouseLeave={() => setHoveredPort(null)}
                      >
                        {/* The type tag says what the port carries; "any" says nothing,
                            and its width cost the name. */}
                        {portTag(output, outKind) && (
                          <span
                            className="flex-shrink-0 rounded-full px-1 font-mono text-[8px] leading-3"
                            style={{
                              backgroundColor: `color-mix(in srgb, ${KIND_COLORS[outKind]} 20%, transparent)`,
                              color: KIND_COLORS[outKind],
                            }}
                          >
                            {portTag(output, outKind)}
                          </span>
                        )}
                        <span className="truncate text-right text-[10px] leading-none text-wf-text-secondary">
                          {output.label}
                        </span>
                        <OutIcon
                          aria-hidden
                          className="h-2.5 w-2.5 flex-shrink-0"
                          style={{ color: KIND_COLORS[outKind] }}
                        />
                      </span>
                      <Handle
                        type="source"
                        position={Position.Right}
                        id={output.name}
                        className={clsx(
                          '!border-wf-handle-border',
                          isLit('out', output.name) && 'wf-handle-lit'
                        )}
                        style={{
                          top: '50%',
                          backgroundColor: KIND_COLORS[outKind],
                          width: 12,
                          height: 12,
                          borderWidth: 2,
                        }}
                      />
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Failure paths, set apart. A dashed group that reads as "only if it goes
          wrong", so the 86 error outputs across the catalog stop competing with
          results for the reader's attention. */}
      {errorPorts.length > 0 && (
        <div className="border-t border-dashed border-[var(--surface-border)] py-1">
          {errorPorts.map((port) => (
            <div
              key={port.name}
              className="relative flex h-6 items-center justify-end gap-1 pl-2.5 pr-2"
            >
              <span
                className="flex min-w-0 items-center justify-end gap-1 opacity-70"
                onMouseEnter={(e) =>
                  setHoveredPort({
                    port,
                    direction: 'output',
                    side: 'right',
                    anchor: anchorRowIn(e.currentTarget, '.react-flow__node'),
                  })
                }
                onMouseLeave={() => setHoveredPort(null)}
              >
                <span className="truncate text-right text-[10px] leading-none text-wf-text-secondary">
                  {port.label}
                </span>
                <AlertTriangle
                  aria-hidden
                  className="h-2.5 w-2.5 flex-shrink-0"
                  style={{ color: KIND_COLORS.error }}
                />
              </span>
              <Handle
                type="source"
                position={Position.Right}
                id={port.name}
                className={clsx(
                  '!border-wf-handle-border',
                  isLit('out', port.name) && 'wf-handle-lit'
                )}
                style={{
                  top: '50%',
                  backgroundColor: KIND_COLORS.error,
                  width: 12,
                  height: 12,
                  borderWidth: 2,
                }}
              />
            </div>
          ))}
        </div>
      )}

      {/* Port detail, beside the port. Only while pointing at one.

          Portalled to `body`: a React Flow node is its own stacking context, so
          a card rendered inside one is painted UNDER the next node whatever its
          z-index — and the viewport's transform would make `fixed` resolve
          against the viewport, not the window. Positioned from the row's
          screen-space rect, and flipped up when the port sits low enough that a
          long field list would run off the bottom. */}
      {hoveredPort &&
        createPortal(
          <PortHoverCard
            port={hoveredPort.port}
            direction={hoveredPort.direction}
            rejection={
              hoveredPort.direction === 'input' && sourcePortForDrag
                ? explainPorts(sourcePortForDrag, hoveredPort.port)
                : null
            }
            accepting={
              hoveredPort.direction === 'input' &&
              !!sourcePortForDrag &&
              !explainPorts(sourcePortForDrag, hoveredPort.port)
            }
            className="fixed z-floating"
            style={overlayStyle(hoveredPort.anchor, hoveredPort.side)}
          />,
          document.body
        )}
    </div>
  );
});

AINode.displayName = 'AINode';

export default AINode;
