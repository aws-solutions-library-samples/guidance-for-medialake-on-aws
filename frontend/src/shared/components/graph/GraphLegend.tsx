/**
 * The legend and the cap indicator.
 *
 * The legend is MODE-AWARE. Rendered unconditionally, it told a list-mode reader
 * "Dashed = time-anchored" (there are no strokes) and "Click a node to open it"
 * (there are no nodes, there are rows — and two row kinds deliberately have no
 * control at all). That is the dead-affordance standard this component set applies to
 * controls, applied to the copy that describes them; for a screen-reader user
 * "dashed" is not merely irrelevant, it is uninterpretable.
 *
 * Only the `+N` line survives both modes, because the list carries the same count.
 *
 * Renders NOTHING without a `truncation` block: the cap is server policy, read from
 * the response, and a legend without it would be explaining marks whose quantities
 * this surface cannot state.
 */

import type { GraphLegendLabels } from './labels';
import type { GraphTruncation, GraphViewMode } from './types';

export interface GraphLegendProps {
  truncation: GraphTruncation | null | undefined;
  mode: GraphViewMode;
  labels: GraphLegendLabels;
}

export function GraphLegend({ truncation, mode, labels }: GraphLegendProps) {
  if (!truncation) return null;
  return (
    <div
      className="flex flex-wrap items-center gap-3 border-t border-surface-border px-4 py-2.5"
      data-testid="graph-footer"
      data-mode={mode}
    >
      {mode === 'graph' ? (
        <span className="text-micro-1 text-ev-micro-muted">{labels.timeAnchored}</span>
      ) : null}
      {/*
        The legend states the chip is a COUNT, not a control — the one line that must
        change back when the edge-page cursor lands.
      */}
      <span className="text-micro-1 text-ev-micro-muted">{labels.truncation}</span>
      <span className="text-micro-1 text-ev-micro-muted">
        {mode === 'graph' ? labels.click : labels.rowClick}
      </span>
      {/* Server policy, READ from the response — never a hardcoded cap. */}
      <span
        className="ml-auto font-mono text-micro-1 text-ev-micro-muted"
        data-testid="graph-cap-indicator"
      >
        <span className="text-ev-accent-positive">{truncation.nodes.loaded}</span>
        {labels.cap({ total: truncation.nodes.total, cap: truncation.nodes.cap })}
      </span>
    </div>
  );
}
