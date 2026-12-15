/**
 * CorrelationTable — the run chain as rows, for readers who want a list rather
 * than a picture, and for chains too large to draw.
 *
 * Renders exactly the nodes and edges the canvas does (`tableRows` is derived from
 * the same graph), so the two views cannot disagree. Virtualised: a 1000-run chain
 * is 1000 rows, and a DOM that size is a scroll-jank generator.
 */

import { useRef } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { useI18n } from '@/i18n';
import { formatRunTimestamp } from '../runStepModel';
import { Badge, Button, type BadgeVariant } from '@/shared/components/ui/primitives';
import type { CorrelationGraph } from '../../api/correlations';
import { runLabel, tableRows, type CorrelationRow } from './correlationGraphModel';

const STATUS_VARIANT: Record<string, BadgeVariant> = {
  running: 'primary',
  succeeded: 'success',
  failed: 'danger',
  timed_out: 'warning',
  aborted: 'default',
  cached: 'default',
};

const ROW_HEIGHT = 44;

export interface CorrelationTableProps {
  graph: CorrelationGraph;
  selectedExecutionId?: string | null;
  onSelectExecution: (executionId: string) => void;
}

export function CorrelationTable({
  graph,
  selectedExecutionId,
  onSelectExecution,
}: CorrelationTableProps) {
  const { t } = useI18n('workflows');
  const rows = tableRows(graph);
  const parentRef = useRef<HTMLDivElement>(null);
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 8,
  });

  return (
    <div className="rounded-lg border border-border" data-testid="correlation-table">
      <div
        role="row"
        className="grid grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1.4fr)_minmax(0,1.4fr)_auto] gap-3 border-b border-border px-3 py-2 text-xs font-medium text-text-secondary"
      >
        <span role="columnheader">{t('PIPELINES.EXECUTIONS.TABLE.PIPELINE')}</span>
        <span role="columnheader">{t('PIPELINES.EXECUTIONS.TABLE.STATUS')}</span>
        <span role="columnheader">{t('PIPELINES.EXECUTIONS.TABLE.STARTED')}</span>
        <span role="columnheader">{t('PIPELINES.CORRELATIONS.TABLE.STARTED_BY')}</span>
        <span role="columnheader" className="sr-only">
          {t('PIPELINES.CORRELATIONS.TABLE.OPEN')}
        </span>
      </div>
      <div ref={parentRef} className="max-h-[60vh] overflow-auto" role="grid">
        <div style={{ height: virtualizer.getTotalSize(), position: 'relative' }}>
          {virtualizer.getVirtualItems().map((item) => {
            const row = rows[item.index];
            const { node } = row;
            const selected = node.executionId === selectedExecutionId;
            return (
              <div
                key={node.executionId}
                role="row"
                aria-selected={selected}
                data-testid={`correlation-row-${node.executionId}`}
                className={[
                  'absolute left-0 right-0 grid grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1.4fr)_minmax(0,1.4fr)_auto] items-center gap-3 border-b border-border px-3 text-sm',
                  selected ? 'bg-surface-bg-hover' : '',
                ].join(' ')}
                style={{ top: item.start, height: item.size }}
              >
                <span role="gridcell" className="flex min-w-0 items-center gap-2">
                  {/* Depth as indentation — the causal column, read as a list. */}
                  <span
                    aria-hidden="true"
                    style={{ width: row.depth * 12 }}
                    className="inline-block shrink-0"
                  />
                  <span className="truncate text-text">{runLabel(node)}</span>
                </span>
                <span role="gridcell">
                  <Badge variant={STATUS_VARIANT[node.status] ?? 'default'}>
                    {t(`PIPELINES.EXECUTIONS.STATUS.${node.status.toUpperCase()}`)}
                  </Badge>
                </span>
                <span role="gridcell" className="text-text-secondary">
                  {node.startTime ? formatRunTimestamp(node.startTime) : '—'}
                </span>
                <span
                  role="gridcell"
                  className="min-w-0 truncate text-xs text-text-secondary"
                  data-testid={`correlation-started-by-${node.executionId}`}
                >
                  <StartedBy row={row} onSelectExecution={onSelectExecution} />
                </span>
                <span role="gridcell">
                  <Button
                    size="sm"
                    variant="ghost"
                    onPress={() => onSelectExecution(node.executionId)}
                    aria-label={t('PIPELINES.CORRELATIONS.TABLE.OPEN_RUN', {
                      pipeline: runLabel(node),
                    })}
                  >
                    {t('PIPELINES.CORRELATIONS.TABLE.OPEN')}
                  </Button>
                </span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

/**
 * The "Started by" cell. Names the causing run by its pipeline (never a bare
 * execution id) and, because that run is in this chain, opens it on press — the
 * same drawer the row's own Open button uses. Every other case is stated in
 * words: a cause the server resolved to a run outside the chain, an event that
 * named no run, or a root.
 */
function StartedBy({
  row,
  onSelectExecution,
}: {
  row: CorrelationRow;
  onSelectExecution: (executionId: string) => void;
}) {
  const { t } = useI18n('workflows');
  const { node, fromNode } = row;

  if (fromNode) {
    const label = runLabel(fromNode);
    const started = fromNode.startTime ? formatRunTimestamp(fromNode.startTime) : null;
    return (
      <button
        type="button"
        onClick={() => onSelectExecution(fromNode.executionId)}
        title={started ? `${label} · ${started}` : label}
        aria-label={t('PIPELINES.CORRELATIONS.TABLE.OPEN_RUN', { pipeline: label })}
        className="max-w-full truncate text-left text-primary hover:underline focus-visible:underline focus-visible:outline-none"
      >
        {label}
      </button>
    );
  }
  if (node.causeResolution === 'resolved') {
    // Resolved, but the causing run is not in the set (archived or not visible).
    return (
      <span title={t('PIPELINES.CORRELATIONS.TABLE.OUTSIDE_CHAIN_HINT')}>
        {t('PIPELINES.CORRELATIONS.TABLE.OUTSIDE_CHAIN')}
      </span>
    );
  }
  if (node.causeResolution === 'unresolved') {
    return (
      <span title={t('PIPELINES.CORRELATIONS.CAUSE_UNRESOLVED')}>
        {t('PIPELINES.CORRELATIONS.CAUSE_UNRESOLVED_SHORT')}
      </span>
    );
  }
  return <span>{t('PIPELINES.CORRELATIONS.TABLE.ROOT')}</span>;
}
