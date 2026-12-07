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

export interface WaveGroupNodeData extends Record<string, unknown> {
  /** Raw wave state name (e.g. "Wave_1"). */
  waveName: string;
  /** Display number parsed from the name; null → render the raw name. */
  waveNumber: string | null;
  /** Container status from the step projection (running/succeeded/failed…). */
  status?: string;
  width: number;
  height: number;
}

export const WaveGroupNode = memo(function WaveGroupNode({ data }: NodeProps) {
  const { t } = useI18n('workflows');
  const { waveName, waveNumber, status, width, height } = data as WaveGroupNodeData;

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
        </span>
      </div>
    </div>
  );
});
