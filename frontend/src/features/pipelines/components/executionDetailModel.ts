/**
 * executionDetailModel — pure helpers for the execution detail behaviors.
 *
 * Framework-free so the load-bearing behavior (which node to anchor, what an
 * asset-lens viewer may see, whether to keep polling) is unit-testable without
 * rendering. The components consume these.
 */

import type { NodeStatus, TimelineEntry } from '../types';

// --- 5.7 Failure-first --------------------------------------------------------

/**
 * Pick the step to auto-anchor + auto-expand. On a failed run this is the
 * failing node (first failed/timed_out step in order); otherwise none.
 */
export function pickAnchorStep(steps: TimelineEntry[]): string | undefined {
  const failed = steps.find((s) => s.status === 'failed' || s.status === 'timed_out');
  return failed?.stepName;
}

/** The summary error echo for a failed run. */
export function failureSummary(
  steps: TimelineEntry[]
): { stepName: string; errorType?: string; errorMessage?: string } | null {
  const failed = steps.find((s) => s.status === 'failed' || s.status === 'timed_out');
  if (!failed) return null;
  return {
    stepName: failed.stepName,
    errorType: failed.errorType,
    errorMessage: failed.errorMessage,
  };
}

export type DetailLens = 'full' | 'asset';

/**
 * The lens the viewer gets (mirrors the backend): FULL when they can read the
 * pipeline, else ASSET when they can read an involved asset. (Server enforces;
 * this drives what the UI even attempts to render.)
 */
export function detailLens(canReadPipeline: boolean): DetailLens {
  return canReadPipeline ? 'full' : 'asset';
}

/** What the asset lens is permitted to show. */
export interface LensCapabilities {
  showTimeline: boolean;
  showNodeGraph: boolean;
  showCanvasReplay: boolean;
  showOtherAssetChips: boolean;
}

export function lensCapabilities(lens: DetailLens): LensCapabilities {
  if (lens === 'full') {
    return {
      showTimeline: true,
      showNodeGraph: true,
      showCanvasReplay: true,
      showOtherAssetChips: true,
    };
  }
  // asset lens: only this asset's participation — no graph/timeline/replay.
  return {
    showTimeline: false,
    showNodeGraph: false,
    showCanvasReplay: false,
    showOtherAssetChips: false,
  };
}

const TERMINAL: NodeStatus[] = ['succeeded', 'failed', 'skipped', 'timed_out', 'aborted', 'reused'];

/** Execution-level: is the run still in-flight (→ keep polling / live)? */
export function isExecutionLive(executionStatus: string): boolean {
  return executionStatus === 'running';
}

/**
 * A node whose status hasn't arrived yet renders neutral `pending`, not an error
 * (status-absent tolerance). Returns the status
 * to display given a possibly-missing incoming status.
 */
export function displayNodeStatus(status: NodeStatus | undefined | null): NodeStatus {
  return status ?? 'pending';
}

/** Whether the detail/timeline should keep refetching (live populate, 5.9). */
export function shouldPollTimeline(executionStatus: string): boolean {
  return isExecutionLive(executionStatus);
}

export function isTerminalNode(status: NodeStatus): boolean {
  return TERMINAL.includes(status);
}

// --- 7.6 Composition drill-through ---------------------------------------------

/** Marker the completion router appends to a failed sub-pipeline step's cause. */
const CHILD_EXEC_RE = /child_execution_id=([A-Za-z0-9_-]+)/;

/**
 * Extract the spawned child execution id from a sub-pipeline step, if any
 * Prefers the structured field; falls back to the
 * `[child_execution_id=…]` marker the router embeds in the failure cause so
 * failed children drill through even before structured step I/O lands.
 */
export function childExecutionIdForStep(step: TimelineEntry): string | undefined {
  if (step.childExecutionId) return step.childExecutionId;
  const match = step.errorMessage?.match(CHILD_EXEC_RE);
  return match?.[1];
}
