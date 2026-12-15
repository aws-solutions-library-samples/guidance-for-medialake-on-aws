/**
 * StepTimeline — per-node execution timeline.
 *
 * Vertical stepper in execution order: StatusPill + node name + type@version +
 * a compact duration bar (proportional to the node's share of total; decorative,
 * duration also in text). Choice → "branch taken: X" chip AND explicit muted
 * "not taken" branch items (full graph parity with the canvas); Map → "N items".
 * Large runs render a page of rows at a time, and say so: "showing N of M", with
 * buttons to reveal the rest in either direction. The list used to stop at 60
 * rows with no sign that it had, so the steps past it could not be reached.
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

import { useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { RefreshCcw } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { formatElapsed } from '@/shared/utils/format';
import { StatusPill } from './StatusPill';
import type { RunStepMeta } from './runStepModel';
import type { TimelineEntry } from '../types';

/** Rows rendered at first, and revealed per "show more" press. */
const PAGE_SIZE = 60;

/** A step to bring into view. A new `nonce` re-runs it for the same step. */
export interface TimelineFocus {
  stepName: string;
  nonce: number;
}

export interface StepTimelineProps {
  steps: TimelineEntry[];
  /** step_name to auto-anchor/expand (failure-first). */
  anchorStepName?: string;
  /**
   * A step the reader asked to go to (an Upstream link). It is revealed if it
   * is outside the rendered page, scrolled into view and marked.
   */
  focus?: TimelineFocus | null;
  /**
   * What each step is called in the run's as-ran definition, keyed by step name.
   * With it a row leads with the node's label (what the canvas shows) and keeps
   * the alias beside it; without it the row reads as it always did.
   */
  stepMeta?: ReadonlyMap<string, RunStepMeta>;
  renderRowBody?: (step: TimelineEntry) => React.ReactNode;
}

/** One top-level render unit: a plain step, or a wave container + members. */
interface TimelineUnit {
  entry: TimelineEntry;
  members: TimelineEntry[];
}

function durationText(ms?: number): string {
  return formatElapsed(ms) || '—';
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

/** How many steps a run of units holds — a wave counts as its members. */
function countSteps(units: TimelineUnit[]): number {
  return units.reduce((total, unit) => total + (unit.entry.isWave ? unit.members.length : 1), 0);
}

function unitIndexOf(units: TimelineUnit[], stepName: string | undefined): number {
  if (!stepName) return -1;
  return units.findIndex(
    (u) => u.entry.stepName === stepName || u.members.some((m) => m.stepName === stepName)
  );
}

export function StepTimeline({
  steps,
  anchorStepName,
  focus,
  stepMeta,
  renderRowBody,
}: StepTimelineProps) {
  const { t } = useI18n('workflows');
  const listRef = useRef<HTMLOListElement>(null);
  // Rows the reader asked for beyond the first page, in each direction.
  const [revealed, setRevealed] = useState({ before: 0, after: 0 });

  const maxDuration = useMemo(() => Math.max(1, ...steps.map((s) => s.durationMs ?? 0)), [steps]);
  const units = useMemo(() => groupTimeline(steps), [steps]);

  // The rendered page starts at the top, unless the step being pointed at (a
  // followed link, else the deep-linked anchor) lies beyond it — then the page
  // is taken around that step, so it is on screen without rendering the whole run.
  const targetIndex = unitIndexOf(units, focus?.stepName ?? anchorStepName);
  const pageStart = targetIndex >= PAGE_SIZE ? targetIndex - Math.floor(PAGE_SIZE / 2) : 0;
  const start = Math.max(0, pageStart - revealed.before);
  const end = Math.min(units.length, pageStart + PAGE_SIZE + revealed.after);
  const windowed = units.slice(start, end);

  // Bring a followed link's step into view. `scrollIntoView` is optional-called
  // because not every environment implements it.
  const focusStepName = focus?.stepName;
  const focusNonce = focus?.nonce;
  useEffect(() => {
    if (!focusStepName) return;
    const rows = listRef.current?.querySelectorAll<HTMLElement>('[data-step]') ?? [];
    for (const row of rows) {
      if (row.dataset.step === focusStepName) {
        row.scrollIntoView?.({ block: 'center' });
        break;
      }
    }
  }, [focusStepName, focusNonce]);

  // A deep link (`?step=`) opens its step already expanded, but the drawer
  // opened at the top, so the reader landed on the run summary with the step
  // far below. Bring it to the top of the view once, when its row first exists.
  const anchorScrolledRef = useRef<string | null>(null);
  const windowedCount = windowed.length;
  useEffect(() => {
    if (!anchorStepName || focusStepName || anchorScrolledRef.current === anchorStepName) return;
    const rows = listRef.current?.querySelectorAll<HTMLElement>('[data-step]') ?? [];
    for (const row of rows) {
      if (row.dataset.step === anchorStepName) {
        row.scrollIntoView?.({ block: 'start' });
        anchorScrolledRef.current = anchorStepName;
        break;
      }
    }
  }, [anchorStepName, focusStepName, windowedCount]);

  if (steps.length === 0) {
    return (
      <p className="text-sm text-text-secondary" data-testid="timeline-empty">
        {t('PIPELINES.EXECUTIONS.DETAIL.STEPS_PLACEHOLDER')}
      </p>
    );
  }

  const earlier = units.slice(Math.max(0, start - PAGE_SIZE), start);
  const later = units.slice(end, end + PAGE_SIZE);
  const partial = start > 0 || end < units.length;

  return (
    <div className="space-y-2">
      {/* Never a silent cut-off: when rows are held back, say how many. */}
      {partial && (
        <p className="text-xs text-text-secondary" data-testid="timeline-showing">
          {t('PIPELINES.EXECUTIONS.DETAIL.STEPS_SHOWING', {
            shown: countSteps(windowed),
            total: countSteps(units),
          })}
        </p>
      )}
      {earlier.length > 0 && (
        <Button
          variant="outline"
          size="sm"
          onPress={() => setRevealed((r) => ({ ...r, before: r.before + PAGE_SIZE }))}
          data-testid="timeline-show-earlier"
        >
          {t('PIPELINES.EXECUTIONS.DETAIL.STEPS_SHOW_EARLIER', { n: countSteps(earlier) })}
        </Button>
      )}
      <ol ref={listRef} className="space-y-2" role="list" data-testid="step-timeline">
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
                    focusStepName={focusStepName}
                    meta={stepMeta?.get(member.stepName)}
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
              focusStepName={focusStepName}
              meta={stepMeta?.get(entry.stepName)}
              renderRowBody={renderRowBody}
            />
          )
        )}
      </ol>
      {later.length > 0 && (
        <Button
          variant="outline"
          size="sm"
          onPress={() => setRevealed((r) => ({ ...r, after: r.after + PAGE_SIZE }))}
          data-testid="timeline-show-more"
        >
          {t('PIPELINES.EXECUTIONS.DETAIL.STEPS_SHOW_MORE', { n: countSteps(later) })}
        </Button>
      )}
    </div>
  );
}

interface StepRowProps {
  step: TimelineEntry;
  maxDuration: number;
  anchorStepName?: string;
  focusStepName?: string;
  meta?: RunStepMeta;
  renderRowBody?: (step: TimelineEntry) => React.ReactNode;
}

function StepRow({
  step,
  maxDuration,
  anchorStepName,
  focusStepName,
  meta,
  renderRowBody,
}: StepRowProps) {
  const { t } = useI18n('workflows');
  const focused = step.stepName === focusStepName;
  return (
    <li
      role="listitem"
      data-step={step.stepName}
      data-anchored={step.stepName === anchorStepName ? 'true' : undefined}
      data-focused={focused ? 'true' : undefined}
      className={clsx(
        'rounded-md border bg-surface p-3',
        // The step a link brought the reader to is marked, so it is found on arrival.
        focused ? 'border-primary ring-1 ring-primary' : 'border-border'
      )}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <StatusPill status={step.status} />
        {/* The node's label when the definition gives one — the name the canvas
            shows — with the alias kept beside it, since logs and references use it. */}
        <span className="min-w-0 truncate font-medium text-text" data-testid="step-name">
          {meta?.label ?? step.stepName}
        </span>
        {meta?.label && meta.label !== step.stepName && (
          <span className="min-w-0 max-w-full truncate font-mono text-xs text-text-secondary">
            {step.stepName}
          </span>
        )}
        {(step.nodeVersion || meta?.nodeType) && (
          // A long id must truncate inside the row, not push the row past the
          // modal edge (min-w-0 + truncate; the row wraps first). The node TYPE
          // when known, matching the canvas; the instance id only as a fallback.
          <span className="min-w-0 max-w-full truncate font-mono text-xs text-text-secondary">
            {meta?.nodeType ?? step.nodeInstanceId ?? step.stepName}
            {(step.nodeVersion ?? meta?.version) ? `@${step.nodeVersion ?? meta?.version}` : ''}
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
