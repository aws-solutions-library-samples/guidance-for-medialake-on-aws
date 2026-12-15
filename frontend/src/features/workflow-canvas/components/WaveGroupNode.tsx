/**
 * WaveGroupNode — decorative wave (synthetic Parallel) container on the
 * execution replay canvas.
 *
 * The authored graph has no wave nodes: the ASL compiler batches independent
 * nodes at the same topological level into a `Parallel` state (`Wave_{i}`) at
 * deploy time. In replay/live mode we draw that runtime grouping the way Step
 * Functions does — a labeled box wrapped around the member nodes — so the
 * concurrency actually executed is legible on the canvas. Purely decorative:
 * non-interactive (pointer events pass through), rendered behind members.
 */

import { memo } from 'react';
import type { NodeProps } from '@xyflow/react';
import { useI18n } from '@/i18n';
import type { WaveStatusCounts } from '../utils/canvasExecutionModel';

export interface WaveGroupNodeData extends Record<string, unknown> {
  /** Raw wave state name (e.g. "Wave_1"). */
  waveName: string;
  /** Display number parsed from the name; null → render the raw name. */
  waveNumber: string | null;
  /** Container status from the step projection (running/succeeded/failed…). */
  status?: string;
  /** Ids of the member nodes inside this box. */
  memberIds: string[];
  /** How the members ended — failed, timed out, stopped. Absent until rolled up. */
  counts?: WaveStatusCounts;
  width: number;
  height: number;
}

export const WaveGroupNode = memo(function WaveGroupNode({ data }: NodeProps) {
  const { t } = useI18n('workflows');
  const { waveName, waveNumber, status, counts, width, height } = data as WaveGroupNodeData;

  const label =
    waveNumber != null
      ? t('PIPELINES.EXECUTIONS.DETAIL.WAVE_LABEL', { number: waveNumber })
      : waveName;

  return (
    <div
      style={{ width, height, pointerEvents: 'none' }}
      className="rounded-2xl border-2 border-dashed border-border/70 bg-[var(--surface-bg)]/20"
      data-testid="canvas-wave-group"
      data-wave={waveName}
      data-status={status}
      aria-hidden="true"
    >
      {/* Name top-center, SFN-style. */}
      <div className="flex justify-center">
        <span className="-mt-3 inline-flex items-center gap-1.5 rounded-full border border-border bg-surface px-3 py-0.5 text-xs font-semibold text-text-secondary shadow-sm">
          {label}
          <span className="text-[10px] font-normal uppercase tracking-wide">
            {t('PIPELINES.EXECUTIONS.DETAIL.WAVE_PARALLEL_HINT')}
          </span>
          {/* What happened inside, in words: a failed wave has ONE failed member
              and any number of stopped ones, and the count is what tells them
              apart at a glance. */}
          {counts && counts.failed > 0 && (
            <span className="font-normal text-wf-status-error" data-testid="wave-count-failed">
              {t('CANVAS.EXECUTION.WAVE_FAILED', { n: counts.failed })}
            </span>
          )}
          {counts && counts.timedOut > 0 && (
            <span className="font-normal text-wf-status-warning" data-testid="wave-count-timed-out">
              {t('CANVAS.EXECUTION.WAVE_TIMED_OUT', { n: counts.timedOut })}
            </span>
          )}
          {counts && counts.aborted > 0 && (
            <span className="font-normal text-wf-text-muted" data-testid="wave-count-stopped">
              {t('CANVAS.EXECUTION.WAVE_STOPPED', { n: counts.aborted })}
            </span>
          )}
        </span>
      </div>
    </div>
  );
});
