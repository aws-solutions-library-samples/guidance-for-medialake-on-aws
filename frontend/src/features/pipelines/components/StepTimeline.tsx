/**
 * StepTimeline — per-node execution timeline.
 *
 * Vertical stepper in execution order: StatusPill + node name + type@version +
 * a compact duration bar (proportional to the node's share of total; decorative,
 * duration also in text). Choice → "branch taken: X" chip AND explicit muted
 * "not taken" branch items (full graph parity with the canvas); Map → "N items".
 * Virtualized for large runs (only windowed rows rendered).
 *
 * Waves: the ASL compiler batches independent nodes at the same topological
 * level into a synthetic `Parallel` container (`Wave_{i}`); the API annotates
 * the timeline with that structure (`isWave` / `waveMembers` / `parentWave`).
 * A wave renders as a container — name top-center, its member steps stacked
 * inside — mirroring how Step Functions draws a Parallel state, so runtime
 * concurrency is legible without pretending the wave is an authored step.
 *
 * The row body (I/O accordion) is `NodeIoInspector`; this owns the stepper + duration
 * bar + branch/map chips + the failure-first anchor hook.
 */

import { useMemo } from 'react';
import { RefreshCcw } from 'lucide-react';
import { useI18n } from '@/i18n';
import { StatusPill } from './StatusPill';
import type { TimelineEntry } from '../types';

const MAX_NONVIRTUAL = 60; // above this, window the list (simple windowing)

export interface StepTimelineProps {
  steps: TimelineEntry[];
  /** step_name to auto-anchor/expand (failure-first). */
  anchorStepName?: string;
  renderRowBody?: (step: TimelineEntry) => React.ReactNode;
}

/** One top-level render unit: a plain step, or a wave container + members. */
interface TimelineUnit {
  entry: TimelineEntry;
  members: TimelineEntry[];
}

function durationText(ms?: number): string {
  if (ms == null) return '—';
  if (ms < 1000) return `${ms}ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)}s`;
  const m = Math.floor(s / 60);
  return `${m}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
}

/** "Wave_1" / "Wave_1_2" → the wave number for display; null when not wave-shaped. */
function waveNumber(stepName: string): string | null {
  const match = /^Wave_(\d+)(?:_\d+)?$/.exec(stepName);
  return match ? match[1] : null;
}

/**
 * Group ordered timeline entries into top-level units: wave containers absorb
 * their members (in `waveMembers` order); members whose container row is
 * missing stay flat (honest fallback — never hide a step).
 */
function groupTimeline(steps: TimelineEntry[]): TimelineUnit[] {
  const waveNames = new Set(steps.filter((s) => s.isWave).map((s) => s.stepName));
  const byName = new Map(steps.map((s) => [s.stepName, s]));

  const units: TimelineUnit[] = [];
  for (const step of steps) {
    if (step.parentWave && waveNames.has(step.parentWave)) continue; // renders inside its wave
    if (step.isWave) {
      const members = (step.waveMembers ?? [])
        .map((name) => byName.get(name))
        .filter((s): s is TimelineEntry => s != null);
      units.push({ entry: step, members });
    } else {
      units.push({ entry: step, members: [] });
    }
  }
  return units;
}

export function StepTimeline({ steps, anchorStepName, renderRowBody }: StepTimelineProps) {
  const { t } = useI18n('workflows');

  const maxDuration = useMemo(() => Math.max(1, ...steps.map((s) => s.durationMs ?? 0)), [steps]);
  const units = useMemo(() => groupTimeline(steps), [steps]);

  if (steps.length === 0) {
    return (
      <p className="text-sm text-text-secondary" data-testid="timeline-empty">
        {t('PIPELINES.EXECUTIONS.DETAIL.STEPS_PLACEHOLDER')}
      </p>
    );
  }

  // Simple windowing over top-level units: render around the anchor when the
  // list is large so a ~1000-step run stays responsive.
  const windowed =
    units.length > MAX_NONVIRTUAL && anchorStepName
      ? windowAround(units, anchorStepName, MAX_NONVIRTUAL)
      : units.slice(0, MAX_NONVIRTUAL);

  return (
    <ol className="space-y-2" role="list" data-testid="step-timeline">
      {windowed.map(({ entry, members }) =>
        entry.isWave ? (
          <li
            key={`${entry.stepName}#${entry.attempt}`}
            role="listitem"
            data-step={entry.stepName}
            data-testid="wave-container"
            className="rounded-lg border border-dashed border-border/80 bg-[var(--surface-bg)]/40 p-2"
          >
            {/* Wave header — name top-center, like an SFN Parallel container. */}
            <div className="flex items-center justify-center gap-2 px-1 pb-2 pt-1">
              <StatusPill status={entry.status} />
              <span className="text-sm font-semibold tracking-wide text-text">
                {waveNumber(entry.stepName) != null
                  ? t('PIPELINES.EXECUTIONS.DETAIL.WAVE_LABEL', {
                      number: waveNumber(entry.stepName),
                    })
                  : entry.stepName}
              </span>
              <span className="rounded-full border border-border px-2 py-0.5 text-[10px] uppercase tracking-wide text-text-secondary">
                {t('PIPELINES.EXECUTIONS.DETAIL.WAVE_PARALLEL_HINT')}
              </span>
              <span className="font-mono text-xs tabular-nums text-text-secondary">
                {durationText(entry.durationMs)}
              </span>
            </div>
            {/* Members stacked inside the container, flowing down. */}
            <ol className="space-y-2" role="list">
              {members.map((member) => (
                <StepRow
                  key={`${member.stepName}#${member.attempt}`}
                  step={member}
                  maxDuration={maxDuration}
                  anchorStepName={anchorStepName}
                  renderRowBody={renderRowBody}
                />
              ))}
            </ol>
          </li>
        ) : (
          <StepRow
            key={`${entry.stepName}#${entry.attempt}`}
            step={entry}
            maxDuration={maxDuration}
            anchorStepName={anchorStepName}
            renderRowBody={renderRowBody}
          />
        )
      )}
    </ol>
  );
}

interface StepRowProps {
  step: TimelineEntry;
  maxDuration: number;
  anchorStepName?: string;
  renderRowBody?: (step: TimelineEntry) => React.ReactNode;
}

function StepRow({ step, maxDuration, anchorStepName, renderRowBody }: StepRowProps) {
  const { t } = useI18n('workflows');
  return (
    <li
      role="listitem"
      data-step={step.stepName}
      data-anchored={step.stepName === anchorStepName ? 'true' : undefined}
      className="rounded-md border border-border bg-surface p-3"
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <StatusPill status={step.status} />
        <span className="min-w-0 truncate font-medium text-text">{step.stepName}</span>
        {step.nodeVersion && (
          // A long node-instance id must truncate inside the row, not push the
          // row past the modal edge (min-w-0 + truncate; the row wraps first).
          <span className="min-w-0 max-w-full truncate font-mono text-xs text-text-secondary">
            {step.nodeInstanceId ?? step.stepName}@{step.nodeVersion}
          </span>
        )}
        <span className="ml-auto shrink-0 font-mono text-xs tabular-nums text-text-secondary">
          {durationText(step.durationMs)}
        </span>
      </div>

      {/* Decorative proportional duration bar (duration also in text above). */}
      <div className="mt-2 h-1 w-full overflow-hidden rounded-full bg-[var(--surface-bg)]">
        <div
          className="h-full rounded-full bg-primary/60"
          style={{ width: `${Math.round(((step.durationMs ?? 0) / maxDuration) * 100)}%` }}
          aria-hidden="true"
        />
      </div>

      {/* Choice branch-taken chip + Map item-count chip. */}
      <div className="mt-2 flex flex-wrap gap-2">
        {/* Honest reuse labeling: a reused step is
            plainly labeled — "this ran" and "this was reused" are never
            conflated. Icon + text, never color-only (WCAG 2.1 AA). */}
        {(step.reused || step.status === 'reused') && (
          <span
            className="inline-flex items-center gap-1 rounded-full border border-border px-2 py-0.5 text-xs text-text-secondary"
            data-testid="reused-chip"
          >
            <RefreshCcw size={11} aria-hidden="true" />
            {step.reusedFromExecutionId
              ? t('PIPELINES.EXECUTIONS.DETAIL.REUSED_FROM', {
                  executionId: step.reusedFromExecutionId,
                })
              : t('PIPELINES.EXECUTIONS.STATUS.REUSED')}
          </span>
        )}
        {step.branchTaken && (
          <span className="rounded-full border border-border px-2 py-0.5 text-xs text-text-secondary">
            {t('PIPELINES.EXECUTIONS.DETAIL.BRANCH_TAKEN', { branch: step.branchTaken })}
          </span>
        )}
        {step.itemCount != null && (
          <span className="rounded-full border border-border px-2 py-0.5 text-xs text-text-secondary">
            {t('PIPELINES.EXECUTIONS.DETAIL.MAP_ITEMS', { count: step.itemCount })}
          </span>
        )}
        {step.attemptCount > 1 && (
          <span className="rounded-full border border-border px-2 py-0.5 text-xs text-text-secondary">
            {t('PIPELINES.EXECUTIONS.DETAIL.ATTEMPTS', { count: step.attemptCount })}
          </span>
        )}
      </div>

      {renderRowBody?.(step)}
    </li>
  );
}

function windowAround(units: TimelineUnit[], anchor: string, size: number): TimelineUnit[] {
  const idx = units.findIndex(
    (u) => u.entry.stepName === anchor || u.members.some((m) => m.stepName === anchor)
  );
  if (idx < 0) return units.slice(0, size);
  const half = Math.floor(size / 2);
  const start = Math.max(0, idx - half);
  return units.slice(start, start + size);
}
