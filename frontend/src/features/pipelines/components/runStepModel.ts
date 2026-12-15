/**
 * runStepModel — how one run's steps read, shared by the run panel, the run
 * canvas and the run chain.
 *
 * Four facts live here so the views cannot disagree about them:
 *
 * - which step rows are the compiler's own plumbing rather than something the
 *   author placed (`isInternalStep`),
 * - what a step is CALLED (the node label the canvas shows, not the alias),
 * - which branch a conditional step took, and
 * - how a run's timestamps are written.
 */

import { formatDateTime } from '@/shared/utils';

// Timestamps

/**
 * One timestamp format for every run view: the reader's own clock, to the second.
 *
 * The list showed seconds and the panel, the canvas bar and the run chain did
 * not, so the same run read as two different instants depending on where it was
 * opened — and runs started seconds apart looked simultaneous.
 */
const RUN_TIMESTAMP_FORMAT: Intl.DateTimeFormatOptions = {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
};

export function formatRunTimestamp(value: Date | string | number | null | undefined): string {
  return formatDateTime(value, RUN_TIMESTAMP_FORMAT);
}

// Internal steps

/**
 * States the ASL compiler adds around an authored step: the Choice behind a
 * conditional branch, the join gates in front of a multi-input step, the error
 * handlers. They are recorded like any other state, so the timeline lists them
 * beside the steps the author placed.
 *
 * `__chunk` is deliberately NOT internal: a map's processor runs under the map's
 * compiled name (`fan_out__chunk`), so that row is the only record of real work.
 */
const INTERNAL_SUFFIX = /__(?!chunk$)[a-z][a-z0-9_]*$/;
const INTERNAL_HANDLER = /^Handle_.+_(Error|Heartbeat)$/;

export function isInternalStep(stepName: string): boolean {
  return INTERNAL_HANDLER.test(stepName) || INTERNAL_SUFFIX.test(stepName);
}

const FAILURE_STATUSES = new Set(['failed', 'timed_out']);

interface StepLike {
  stepName: string;
  status?: string;
  isWave?: boolean;
}

/**
 * The steps to list when internal ones are hidden.
 *
 * An internal step that FAILED stays when no authored step failed: then it is
 * the only place the run's failure is recorded, and hiding it would show a
 * failed run with every listed step green.
 */
export function visibleSteps<T extends StepLike>(steps: T[], showInternal: boolean): T[] {
  if (showInternal) return steps;
  const authoredFailure = steps.some(
    (step) =>
      !step.isWave && !isInternalStep(step.stepName) && FAILURE_STATUSES.has(step.status ?? '')
  );
  return steps.filter((step) => {
    if (!isInternalStep(step.stepName)) return true;
    return !authoredFailure && FAILURE_STATUSES.has(step.status ?? '');
  });
}

export function countInternalSteps(steps: StepLike[]): number {
  return steps.filter((step) => isInternalStep(step.stepName)).length;
}

// Root failure

interface FailedStepLike extends StepLike {
  endTime?: string;
  errorMessage?: string;
}

/**
 * The step a failed run failed AT: the earliest authored step to fail, since
 * anything failing later did so in a run already going down. An internal handler
 * is the answer only when nothing authored failed.
 */
export function rootFailedStep<T extends FailedStepLike>(
  steps: T[],
  failedStateName?: string | null
): T | undefined {
  const failed = steps.filter((step) => !step.isWave && FAILURE_STATUSES.has(step.status ?? ''));
  if (failed.length === 0) return undefined;
  const named = failedStateName
    ? failed.find((step) => step.stepName === failedStateName)
    : undefined;
  if (named) return named;
  const authored = failed.filter((step) => !isInternalStep(step.stepName));
  const pool = authored.length > 0 ? authored : failed;
  const endedAt = (step: FailedStepLike) => {
    const ms = Date.parse(step.endTime ?? '');
    return Number.isNaN(ms) ? Number.POSITIVE_INFINITY : ms;
  };
  return pool.reduce((first, step) => (endedAt(step) < endedAt(first) ? step : first));
}

// Step names and branches

export interface RunStepMeta {
  /** The label the author gave the node — what the canvas shows. */
  label?: string;
  nodeType?: string;
  version?: string;
  /** A conditional step's branches, in rule order. Empty for every other node. */
  branches: Array<{ handle: string; label: string }>;
}

interface SnapshotNodeLike {
  instanceId?: string;
  alias?: string;
  label?: string;
  nodeType?: string;
  version?: string;
  configuration?: Record<string, unknown> | null;
}

/** Same sanitising the canvas applies to a dynamic output's handle id. */
function handleSuffix(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/[^a-z0-9_-]/g, '_')
    .slice(0, 32)
    .replace(/^[_-]+/, '')
    .replace(/[_-]+$/, '');
}

/**
 * Per-step display facts from the run's as-ran definition, keyed by the step
 * name the timeline records (the node alias, else its instance id).
 */
export function stepMetaFromConfiguration(configuration: unknown): Map<string, RunStepMeta> {
  const out = new Map<string, RunStepMeta>();
  const nodes = (configuration as { nodes?: SnapshotNodeLike[] } | null | undefined)?.nodes;
  if (!Array.isArray(nodes)) return out;
  for (const node of nodes) {
    const key = node.alias || node.instanceId;
    if (!key) continue;
    const rules = node.configuration?.branches;
    const branches = Array.isArray(rules)
      ? rules
          .filter((rule): rule is { id: unknown; label?: unknown } => !!rule && 'id' in rule)
          .map((rule) => ({
            handle: `branch_${handleSuffix(String(rule.id))}`,
            label: String(rule.label || rule.id),
          }))
      : [];
    out.set(key, {
      label: node.label || undefined,
      nodeType: node.nodeType || undefined,
      version: node.version || undefined,
      branches,
    });
  }
  return out;
}

/**
 * The output handle a conditional step's result left by, read off its output
 * document. `undefined` when the document does not say.
 */
export function takenHandleFromOutput(inline: unknown): string | undefined {
  if (!inline || typeof inline !== 'object') return undefined;
  const doc = inline as Record<string, unknown>;
  const handle = doc.source_handle ?? doc.sourceHandle;
  return typeof handle === 'string' && handle ? handle : undefined;
}

/** A taken handle as the author named it; the default route reads as itself. */
export function branchLabelFor(meta: RunStepMeta | undefined, handle: string): string {
  return meta?.branches.find((branch) => branch.handle === handle)?.label ?? handle;
}
