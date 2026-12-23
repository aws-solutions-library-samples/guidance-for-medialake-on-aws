/**
 * ExecutionLog — the prompt's invocations, and the prompt each one sent.
 *
 * The usage area above this answers "how much": executions, tokens, latency,
 * averaged over a period. It cannot answer the questions a prompt owner actually
 * arrives with — which VERSION ran, what did it send, which pipeline called it,
 * and why did that one fail — because a rollup has averaged all of that away.
 *
 * So the rollups keep the summary and this keeps the individual calls, on the
 * central DataGrid so "show me the failures" or "only v2" is a sort or a filter
 * rather than a scroll. A row opens the same panel the asset metadata card opens,
 * showing the prompt as sent.
 *
 * DELIBERATELY NO COST COLUMN. The prompt rollups are tokens, latency and counts
 * only, and they exclude `source == "test"`; money lives on the AI Models page,
 * which accumulates in integer pico-dollars and reports exact decimal strings.
 * A cost column here would either be blank or a second, divergent answer to a
 * question that page already answers properly.
 */

import { useMemo, useState } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { useI18n } from '@/i18n';
import { DataGrid, useDataGrid } from '@/shared/components/ui/data-grid';
import { Spinner } from '@/shared/components/ui/primitives';
import { usePromptExecutions, type PromptExecution } from '../api/provenance';
import { PromptProvenancePanel } from './PromptProvenancePanel';

interface ExecutionLogProps {
  /** Prompt id or slug — the reference the log reads against. */
  promptRef: string;
}

/** Short, stable label for a status the UI has no translation for. */
function statusTone(status?: string): string {
  if (status === 'success') return 'text-status-success-text';
  if (status && status !== 'success') return 'text-status-error-text';
  return 'text-text-secondary';
}

export function ExecutionLog({ promptRef }: ExecutionLogProps) {
  const { t, currentLanguage } = useI18n(['prompts', 'common']);
  const { data, isLoading } = usePromptExecutions(promptRef);
  const [selected, setSelected] = useState<PromptExecution | null>(null);

  const numberFormat = useMemo(() => new Intl.NumberFormat(currentLanguage), [currentLanguage]);
  const dateFormat = useMemo(
    () =>
      new Intl.DateTimeFormat(currentLanguage, {
        dateStyle: 'medium',
        timeStyle: 'short',
      }),
    [currentLanguage]
  );

  // Memoized: `?? []` allocates a new array every render, and an unstable `data`
  // identity sends the grid into a render→new-identity→render loop as soon as
  // sorting state changes. Same reason the models InvocationLog memoizes its rows.
  const rows = useMemo(() => data?.items ?? [], [data]);

  const columns = useMemo<ColumnDef<PromptExecution>[]>(
    () => [
      {
        id: 'executedAt',
        accessorKey: 'executedAt',
        header: t('EXECUTIONS.WHEN'),
        cell: ({ row }) =>
          row.original.executedAt ? dateFormat.format(new Date(row.original.executedAt)) : '—',
      },
      {
        id: 'promptVersion',
        accessorKey: 'promptVersion',
        header: t('EXECUTIONS.VERSION'),
        cell: ({ row }) => {
          const v = row.original.promptVersion;
          const alias = row.original.alias;
          return (
            <span className="whitespace-nowrap">
              {v !== undefined ? `v${v}` : '—'}
              {alias ? <span className="ml-1 text-text-tertiary">{alias}</span> : null}
            </span>
          );
        },
      },
      {
        id: 'status',
        accessorKey: 'status',
        header: t('EXECUTIONS.STATUS'),
        cell: ({ row }) => (
          <span className={statusTone(row.original.status)}>{row.original.status ?? '—'}</span>
        ),
      },
      {
        id: 'modelId',
        accessorKey: 'modelId',
        header: t('EXECUTIONS.MODEL'),
        cell: ({ row }) => (
          <span className="font-mono text-[11px]">{row.original.modelId ?? '—'}</span>
        ),
      },
      {
        id: 'totalTokens',
        accessorFn: (row) => row.usage?.totalTokens ?? 0,
        header: t('EXECUTIONS.TOKENS'),
        cell: ({ row }) =>
          row.original.usage?.totalTokens !== undefined
            ? numberFormat.format(row.original.usage.totalTokens)
            : '—',
      },
      {
        id: 'latencyMs',
        accessorKey: 'latencyMs',
        header: t('EXECUTIONS.LATENCY'),
        cell: ({ row }) =>
          row.original.latencyMs !== undefined
            ? t('EXECUTIONS.MS', { value: numberFormat.format(row.original.latencyMs) })
            : '—',
      },
      {
        // Only answerable since the executions records started carrying the
        // caller's ids; before that every models-originated row had none.
        id: 'nodeId',
        accessorKey: 'nodeId',
        header: t('EXECUTIONS.CALLED_BY'),
        cell: ({ row }) => row.original.nodeId ?? row.original.source ?? '—',
      },
      {
        id: 'compiledPrompt',
        header: t('EXECUTIONS.PROMPT_SENT'),
        enableSorting: false,
        cell: ({ row }) =>
          row.original.compiledPrompt || row.original.payloadRef ? (
            <span className="text-primary">{t('EXECUTIONS.VIEW')}</span>
          ) : (
            <span className="text-text-tertiary">{t('EXECUTIONS.NOT_STORED')}</span>
          ),
      },
    ],
    [t, dateFormat, numberFormat]
  );

  const grid = useDataGrid<PromptExecution>({
    gridId: 'prompts.executions',
    'aria-label': t('EXECUTIONS.TITLE'),
    columns,
    data: rows,
    getRowId: (row) => row.executionId,
    onRowClick: (row) => setSelected(row),
    features: { globalFilter: true, columnFilters: true },
  });

  return (
    <div className="space-y-3" data-testid="prompt-execution-log">
      <div>
        <h3 className="text-sm font-medium text-text">{t('EXECUTIONS.TITLE')}</h3>
        <p className="text-xs text-text-secondary">{t('EXECUTIONS.DESC')}</p>
      </div>

      {isLoading ? (
        <div className="flex justify-center py-8">
          <Spinner size="md" />
        </div>
      ) : rows.length === 0 ? (
        // Distinguish "never ran" from "ran, but the records aged out" — the
        // summary above reads from rollups that outlive these by ~10 months.
        <p className="py-2 text-sm text-text-secondary" data-testid="executions-empty">
          {t('EXECUTIONS.EMPTY')}
        </p>
      ) : (
        <DataGrid controller={grid} />
      )}

      {selected && (
        <PromptProvenancePanel
          isOpen
          onClose={() => setSelected(null)}
          promptRef={promptRef}
          // The row IS the record — no refetch to show what we already rendered.
          // An offloaded payload is not in the list row, so fetch that one by id.
          execution={selected.payloadRef && !selected.compiledPrompt ? undefined : selected}
          invocationId={selected.executionId}
          attribution={{
            promptVersion: selected.promptVersion,
            promptAlias: selected.alias,
            providerId: selected.modelProvider,
            modelId: selected.modelId,
            enforcementMode: selected.enforcementMode,
          }}
          subtitle={selected.executedAt ?? undefined}
        />
      )}
    </div>
  );
}
