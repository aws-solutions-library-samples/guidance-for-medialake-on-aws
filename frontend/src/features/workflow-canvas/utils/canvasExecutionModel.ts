/**
 * canvasExecutionModel — pure canvas-execution logic.
 *
 * Framework-free so the load-bearing behavior of the canvas execution view is
 * unit-testable without React Flow: the mode split + chrome/lock (7.1), as-ran
 * hydration mapping (7.2), the 8-state + off-path node styling (7.3), the mode
 * banner text (7.4), node-inspection gating (7.5), live-transition (7.6), and
 * the contrast/reduced-motion gate (7.7).
 */

import type { NodeStatus } from '../types';

export type CanvasMode = 'edit' | 'replay' | 'live';

export interface CanvasChromeState {
  /** Authoring chrome (header/save/deploy/palette/settings) shown only in edit. */
  showAuthoringChrome: boolean;
  /** Editing disabled in replay/live (edit-lock). */
  editLocked: boolean;
  /** Pan/zoom + node-click stay live in every mode (nav NOT locked). */
  navLocked: boolean;
  /** Edges are read-only in replay/live. */
  readOnlyEdges: boolean;
  /** No dim scrim in replay/live — the mode banner carries state instead. */
  dimScrim: boolean;
}

export function chromeForMode(mode: CanvasMode): CanvasChromeState {
  const authoring = mode === 'edit';
  return {
    showAuthoringChrome: authoring,
    editLocked: !authoring,
    navLocked: false, // pan/zoom + node-click always available
    readOnlyEdges: !authoring,
    dimScrim: false, // retired — mode banner replaces the scrim
  };
}

// --- 7.3 Node status styling (8-state + off-path) ----------------------------

export type CanvasNodeStatus =
  'pending' | 'running' | 'succeeded' | 'failed' | 'skipped' | 'timed_out' | 'aborted' | 'reused';

export interface NodeStyle {
  ringClass: string;
  /** Corner status-icon badge key (rendered by AINode). */
  icon: string;
  /** Compact status text label is ALWAYS shown (never color-only). */
  showLabel: true;
  /** De-emphasis via dashed border + muted-AA token, NEVER opacity. */
  dashed: boolean;
  /** reused renders a read-only "Reused" tag. */
  readOnlyTag?: 'reused';
}

const NODE_STYLE: Record<CanvasNodeStatus, NodeStyle> = {
  pending: {
    ringClass: 'ring-wf-status-idle',
    icon: 'circle-dashed',
    showLabel: true,
    dashed: false,
  },
  running: {
    ringClass: 'ring-2 ring-[var(--wf-status-running-ring)] animate-pulse',
    icon: 'spinner',
    showLabel: true,
    dashed: false,
  },
  succeeded: {
    ringClass: 'ring-wf-status-success',
    icon: 'check-circle',
    showLabel: true,
    dashed: false,
  },
  failed: {
    ringClass: 'ring-2 ring-[var(--wf-status-error-ring)]',
    icon: 'x-circle',
    showLabel: true,
    dashed: false,
  },
  skipped: {
    ringClass: 'ring-wf-status-idle',
    icon: 'minus-circle',
    showLabel: true,
    dashed: true,
  },
  timed_out: { ringClass: 'ring-wf-status-warning', icon: 'clock', showLabel: true, dashed: false },
  aborted: { ringClass: 'ring-wf-status-idle', icon: 'ban', showLabel: true, dashed: false },
  reused: {
    ringClass: 'ring-wf-status-idle',
    icon: 'refresh-ccw',
    showLabel: true,
    dashed: false,
    readOnlyTag: 'reused',
  },
};

export function nodeStyle(status: CanvasNodeStatus): NodeStyle {
  return NODE_STYLE[status] ?? NODE_STYLE.pending;
}

/**
 * A recorded step status → the status the canvas node draws.
 *
 * `aborted` and `timed_out` keep their own states. They used to fold into
 * `error`, which painted a branch Step Functions merely stopped (because a
 * sibling failed) the same red as the branch that failed. `reused` stays
 * `success`: the node carries a separate "Reused" tag for it.
 */
export function toCanvasNodeStatus(stepStatus: string | undefined): NodeStatus {
  switch (stepStatus) {
    case 'running':
      return 'running';
    case 'succeeded':
    case 'reused':
      return 'success';
    case 'failed':
      return 'error';
    case 'timed_out':
      return 'timed_out';
    case 'aborted':
      return 'aborted';
    case 'skipped':
      return 'skipped';
    default:
      return 'idle'; // pending / unknown → neutral
  }
}

/** Step statuses that mean "this step is where something went wrong". */
const ROOT_FAILURE_STATUSES = new Set(['failed', 'timed_out']);

/**
 * The step a failed run actually failed at, or `undefined` when no step failed.
 *
 * A failed Parallel leaves one failed step and any number of stopped siblings,
 * and the reader's first question is which one to open. Prefers the state the
 * execution record names; falls back to the failed step that ended first, since
 * anything that failed later did so in a run that was already going down. Wave
 * containers are never the answer — a wave is `failed` only because a member is.
 */
export function rootFailureStepName(
  steps: Array<{ stepName: string; status?: string; endTime?: string; isWave?: boolean }>,
  failedStateName?: string | null
): string | undefined {
  const failed = steps.filter(
    (step) => !step.isWave && step.status !== undefined && ROOT_FAILURE_STATUSES.has(step.status)
  );
  if (failed.length === 0) return undefined;
  if (failedStateName) {
    const named = failed.find((step) => step.stepName === failedStateName);
    if (named) return named.stepName;
  }
  const endedAt = (step: { endTime?: string }) => {
    const ms = Date.parse(step.endTime ?? '');
    return Number.isNaN(ms) ? Number.POSITIVE_INFINITY : ms;
  };
  return failed.reduce((first, step) => (endedAt(step) < endedAt(first) ? step : first)).stepName;
}

/** How a wave's members ended, counting only the outcomes worth a label. */
export interface WaveStatusCounts {
  failed: number;
  timedOut: number;
  aborted: number;
}

/** Count failed / timed-out / stopped members from their canvas node statuses. */
export function waveStatusCounts(memberStatuses: Array<string | undefined>): WaveStatusCounts {
  const counts: WaveStatusCounts = { failed: 0, timedOut: 0, aborted: 0 };
  for (const status of memberStatuses) {
    if (status === 'error') counts.failed += 1;
    else if (status === 'timed_out') counts.timedOut += 1;
    else if (status === 'aborted') counts.aborted += 1;
  }
  return counts;
}

/** Off-path (unchosen Choice branch / not-on-taken-path) — a treatment, not a
 * status: dashed edge + dashed node + label, never opacity-dimmed. */
export interface OffPathTreatment {
  dashed: true;
  labelKey: string;
  usesOpacity: false;
}

export function offPathTreatment(): OffPathTreatment {
  return { dashed: true, labelKey: 'CANVAS.EXECUTION.NOT_TAKEN', usesOpacity: false };
}

export interface ModeBanner {
  /** i18n key for the banner label. */
  labelKey: string;
  /** For replay: the as-ran + current version pair (diff hint). */
  asRanVersion?: number;
  currentVersion?: number;
  showReadOnlyLock: boolean;
}

export function modeBanner(
  mode: CanvasMode,
  versions?: { asRan?: number; current?: number }
): ModeBanner | null {
  if (mode === 'edit') return null; // no banner in edit
  if (mode === 'live') {
    return { labelKey: 'CANVAS.EXECUTION.LIVE', showReadOnlyLock: true };
  }
  return {
    labelKey: 'CANVAS.EXECUTION.REPLAY',
    asRanVersion: versions?.asRan,
    currentVersion: versions?.current,
    showReadOnlyLock: true,
  };
}

/** Edge styling: taken-path solid (animated in live); unchosen branch dashed. */
export function edgeStyle(
  onTakenPath: boolean,
  mode: CanvasMode
): {
  dashed: boolean;
  animated: boolean;
} {
  return { dashed: !onTakenPath, animated: onTakenPath && mode === 'live' };
}

// --- 7.2 As-ran hydration ----------------------------------------------------

export interface AsRanNode {
  id: string;
  stepName: string;
  status: CanvasNodeStatus;
  onTakenPath: boolean;
}

/**
 * Hydrate canvas nodes from the persisted step timeline against the as-ran
 * manifest node set. A manifest node with no step record renders `pending`
 * (status-absent tolerance); a node not on the taken path is flagged off-path.
 * The graph reflects the definition that RAN (manifest), not the current one.
 */
export function hydrateAsRan(
  manifestNodes: { id: string; stepName: string }[],
  steps: { stepName: string; status: CanvasNodeStatus }[],
  takenPathStepNames: Set<string>
): AsRanNode[] {
  const byStep = new Map(steps.map((s) => [s.stepName, s.status]));
  return manifestNodes.map((n) => ({
    id: n.id,
    stepName: n.stepName,
    status: byStep.get(n.stepName) ?? 'pending',
    onTakenPath: takenPathStepNames.has(n.stepName),
  }));
}

/** Node click opens the dock's Node detail — full lens only (asset lens has no graph). */
export function canInspectNode(lens: 'full' | 'asset'): boolean {
  return lens === 'full';
}

/**
 * Assumed node footprint for wave bounding boxes (AINode is min-w-[160px]
 * max-w-[220px]; height varies with handles). Decorative padding-generous
 * bounds — exact pixel fit is not required, containment legibility is.
 */
export const WAVE_NODE_WIDTH = 224;
export const WAVE_NODE_HEIGHT = 148;
export const WAVE_PADDING = 28;

/** "Wave_1" / "Wave_1_2" → display number; null when not wave-shaped. */
export function waveNumberFromName(stepName: string): string | null {
  const match = /^Wave_(\d+)(?:_\d+)?$/.exec(stepName);
  return match ? match[1] : null;
}

/** Minimal structural node shape (framework-free — no React Flow import). */
export interface PositionedNode {
  id: string;
  position: { x: number; y: number };
  /** Step name the node hydrates from (alias == step_name). */
  alias: string;
}

export interface WaveGroupBox {
  id: string;
  waveName: string;
  waveNumber: string | null;
  status?: string;
  /** Ids of the member nodes this box wraps, so their statuses can be rolled up. */
  memberIds: string[];
  position: { x: number; y: number };
  width: number;
  height: number;
}

/**
 * Compute decorative wave-group boxes from the annotated timeline: one box per
 * wave, bounding its member nodes (alias == step name) with a top-center
 * label — the runtime concurrency the ASL compiler created, drawn the way
 * Step Functions renders a Parallel state. Waves are NOT authored nodes:
 * `detect_waves` batches independent DAG nodes at the same topological level
 * into a synthetic `Parallel` state (`Wave_{i}`) at deploy time, which is why
 * the authored canvas has nothing to show without this overlay.
 */
export function buildWaveGroupBoxes(
  timeline: Array<{ stepName: string; isWave?: boolean; waveMembers?: string[]; status?: string }>,
  nodes: PositionedNode[]
): WaveGroupBox[] {
  const nodeByAlias = new Map(nodes.map((n) => [n.alias, n]));

  const groups: WaveGroupBox[] = [];
  for (const entry of timeline) {
    if (!entry.isWave || !entry.waveMembers?.length) continue;
    const members = entry.waveMembers
      .map((name) => nodeByAlias.get(name))
      .filter((n): n is PositionedNode => n != null);
    if (members.length < 2) continue; // a box around one node is noise

    const minX = Math.min(...members.map((n) => n.position.x)) - WAVE_PADDING;
    const minY = Math.min(...members.map((n) => n.position.y)) - WAVE_PADDING;
    const maxX = Math.max(...members.map((n) => n.position.x + WAVE_NODE_WIDTH)) + WAVE_PADDING;
    const maxY = Math.max(...members.map((n) => n.position.y + WAVE_NODE_HEIGHT)) + WAVE_PADDING;

    groups.push({
      id: `wave-group-${entry.stepName}`,
      waveName: entry.stepName,
      waveNumber: waveNumberFromName(entry.stepName),
      status: entry.status,
      memberIds: members.map((n) => n.id),
      position: { x: minX, y: minY },
      width: maxX - minX,
      height: maxY - minY,
    });
  }
  return groups;
}

/** Apply a live node status event to the as-ran node set (keyed by stepName). */
export function applyLiveNodeEvent(
  nodes: AsRanNode[],
  event: { stepName: string; status: CanvasNodeStatus }
): AsRanNode[] {
  return nodes.map((n) => (n.stepName === event.stepName ? { ...n, status: event.status } : n));
}

/** AA thresholds over the glass composite (build gate). */
export const AA_TEXT_RATIO = 4.5;
export const AA_NONTEXT_RATIO = 3.0;

export function meetsContrast(ratio: number, kind: 'text' | 'nontext'): boolean {
  return ratio >= (kind === 'text' ? AA_TEXT_RATIO : AA_NONTEXT_RATIO);
}

/**
 * Whether canvas motion (spinner, pulsing ring, animated edges) should run.
 * prefers-reduced-motion disables ALL of them (incl. React Flow animated edges,
 * which ignore the media query by default).
 */
export function motionEnabled(prefersReducedMotion: boolean): boolean {
  return !prefersReducedMotion;
}
