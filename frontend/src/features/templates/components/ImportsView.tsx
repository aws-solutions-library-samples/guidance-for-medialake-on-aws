/**
 * The tenant's import history — the `?view=imports` half of the Templates page.
 *
 * The imports surface:
 *
 * - The list is newest-first from the server's base-table read, **filterable by
 *   state**. State names are literal and mono — no friendly synonyms,
 *   because the pill on the job page shows the same literal string and the two
 *   must read as one vocabulary.
 * - The **summary strip is server-computed over the whole partition**:
 *   running, awaiting input, needs recovery, and concurrency used against the
 *   limit. Recomputing any of them from the visible page would show a different
 *   number than the one enforcement uses. Stat cards are a `raised` strip —
 *   there is no Stat primitive.
 * - Each row opens the job's own durable address.
 */
import { useMemo, useState } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { ExternalLink } from 'lucide-react';

import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import { ActorLabel } from '@/shared/components/ui/ActorLabel';
import {
  DataGrid,
  useDataGrid,
  type DataGridColumnDef,
  type RowAction,
  type ServerAdapter,
} from '@/shared/components/ui/data-grid';
import { Select, SelectItem } from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils';

import { useImportsList } from '../api/jobs';
import { progressFor } from '../config/jobProgress';
import type { ImportJobSummary, ImportsListSummary, JobState } from '../types';
import { EmptyCell } from './CatalogBadges';
import { JobStatusPill } from './JobStatusPill';

/** The ten job states, byte-identical to the backend's vocabulary. */
const JOB_STATES: JobState[] = [
  'pending',
  'validating',
  'awaiting_bindings',
  'in_progress',
  'completed',
  'partial_failed',
  'failed',
  'cancelled',
  'rolled_back',
  'partial_rolled_back',
];

type StateFilter = JobState | 'all';

export function ImportsView() {
  const { t } = useI18n(['templates', 'common']);
  const navigate = useNavigate();
  const [stateFilter, setStateFilter] = useState<StateFilter>('all');

  const { data, isLoading, isFetchingNextPage, hasNextPage, isError, fetchNextPage, refetch } =
    useImportsList(stateFilter === 'all' ? undefined : stateFilter);

  const rows = useMemo(() => (data?.pages ?? []).flatMap((page) => page.items), [data]);
  // The strip comes from the freshest read of the partition — page one, which is
  // the page the poll refreshes.
  const summary = data?.pages[0]?.summary;

  const server = useMemo<ServerAdapter<ImportJobSummary>>(
    () => ({
      rows,
      isLoading,
      isFetchingNextPage,
      hasMore: hasNextPage,
      isError,
      fetchNextPage: () => void fetchNextPage(),
      refetch: () => void refetch(),
    }),
    [rows, isLoading, isFetchingNextPage, hasNextPage, isError, fetchNextPage, refetch]
  );

  const openJob = (job: ImportJobSummary) => {
    navigate({
      to: '/workflows/templates/imports/$jobId' as string,
      params: { jobId: job.jobId } as Record<string, string>,
    });
  };

  const columns = useMemo(() => buildColumns(t), [t]);

  const rowActions = useMemo<RowAction<ImportJobSummary>[]>(
    () => [
      {
        id: 'open',
        label: t('templates:IMPORTS_VIEW.OPEN'),
        icon: <ExternalLink size={16} />,
        onAction: openJob,
      },
    ],
    // `openJob` closes over `navigate`, which is stable per router instance.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [t, navigate]
  );

  const stateOptions = useMemo(
    () => [
      { id: 'all' as StateFilter, label: t('templates:IMPORTS_VIEW.ALL_STATES') },
      ...JOB_STATES.map((state) => ({ id: state as StateFilter, label: state })),
    ],
    [t]
  );

  const emptyState = (
    <div className="flex flex-col items-center gap-1 py-10 text-center">
      <p className="text-text text-sm font-medium">{t('templates:IMPORTS_VIEW.EMPTY_TITLE')}</p>
      {/* Empty copy must not imply withholding: nothing has been
          imported yet, or the state filter excludes everything. */}
      <p className="text-text-secondary text-sm">
        {stateFilter === 'all'
          ? t('templates:IMPORTS_VIEW.EMPTY_BODY')
          : t('templates:IMPORTS_VIEW.EMPTY_FILTERED')}
      </p>
    </div>
  );

  const controller = useDataGrid<ImportJobSummary>({
    gridId: 'templates-imports',
    columns,
    getRowId: (job) => job.jobId,
    server,
    // Ordering is the server's newest-first base-table read; a client sort would
    // reorder one page of a paginated history and call it the history.
    features: { sorting: false },
    rowActions,
    rowActionsVariant: 'menu',
    onRowClick: openJob,
    stateRenderers: { empty: emptyState },
    persistViewState: true,
    virtualizationThreshold: 100,
    'aria-label': t('templates:IMPORTS_VIEW.TABLE_CAPTION'),
  });

  return (
    <div className="space-y-4" data-onboarding="templates-imports">
      {summary && <SummaryStrip summary={summary} />}

      <div className="flex flex-wrap items-end justify-between gap-3">
        <Select<(typeof stateOptions)[number]>
          label={t('templates:IMPORTS_VIEW.STATE_FILTER')}
          items={stateOptions}
          selectedKey={stateFilter}
          onSelectionChange={(key) => setStateFilter(key as StateFilter)}
          className="min-w-[220px]"
        >
          {(option) => (
            <SelectItem id={option.id}>
              {/* Literal state names are identifiers — mono. */}
              <span className={option.id === 'all' ? undefined : 'font-mono text-xs'}>
                {option.label}
              </span>
            </SelectItem>
          )}
        </Select>
      </div>

      <div className={surfaceClasses('card')}>
        <DataGrid controller={controller} />
      </div>
    </div>
  );
}

// Summary strip (a `raised` strip, no Stat primitive)

function SummaryStrip({ summary }: { summary: ImportsListSummary }) {
  const { t, currentLanguage } = useI18n('templates');

  // `toLocaleString`, not `String`: these are quantities, and a quantity rendered by
  // string coercion is the one number on the page that ignores the user's locale.
  const count = (value: number) => value.toLocaleString(currentLanguage);

  const cards: Array<{ key: string; label: string; value: string }> = [
    {
      key: 'running',
      label: t('templates:IMPORTS_VIEW.SUMMARY.RUNNING'),
      value: count(summary.running),
    },
    {
      key: 'awaiting',
      label: t('templates:IMPORTS_VIEW.SUMMARY.AWAITING'),
      value: count(summary.awaitingInput),
    },
    {
      key: 'recovery',
      label: t('templates:IMPORTS_VIEW.SUMMARY.NEEDS_RECOVERY'),
      value: count(summary.needsRecovery),
    },
    {
      key: 'slots',
      label: t('templates:IMPORTS_VIEW.SUMMARY.CONCURRENCY'),
      value: `${count(summary.concurrencyUsed)}/${count(summary.concurrencyLimit)}`,
    },
  ];

  return (
    <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
      {cards.map((card) => (
        <div key={card.key} className={`${surfaceClasses('raised')} px-4 py-3`}>
          <dt className="text-text-secondary text-xs">{card.label}</dt>
          <dd className="text-text mt-0.5 text-lg font-semibold tabular-nums">{card.value}</dd>
        </div>
      ))}
    </dl>
  );
}

// Columns

type Translate = (key: string, options?: Record<string, unknown>) => string;

/**
 * Who ran an import.
 *
 * The shared `ActorLabel` owns the policy — see its header for why the users directory
 * is deliberately not consulted. This wrapper exists only to prefer the server's
 * `systemActor` flag over matching the recorded id, which is the authoritative answer
 * for a deploy-time hydration row.
 */
function ActorCell({ job }: { job: ImportJobSummary }) {
  return (
    <ActorLabel
      actorId={job.performedBy}
      isSystem={Boolean(job.systemActor)}
      className="text-text-secondary text-sm"
    />
  );
}

function buildColumns(t: Translate): DataGridColumnDef<ImportJobSummary>[] {
  return [
    {
      id: 'entry',
      header: t('templates:IMPORTS_VIEW.COLUMNS.ENTRY'),
      cell: ({ row }) => {
        const entry = row.original.entry;
        if (!entry?.entryId) return <EmptyCell />;
        return (
          <div className="min-w-0">
            {/* The entry id and version are matched against the catalog — mono. */}
            <span className="font-mono text-xs">
              {entry.entryId}
              {entry.version ? `@${entry.version}` : ''}
            </span>
            <span className="text-text-secondary block text-xs">
              {t(`templates:IMPORTS_VIEW.PLANE.${toKeySegment(entry.plane ?? 'unknown')}`, {
                defaultValue: entry.plane ?? '',
              })}
              {/* An update in a list called "Imports" is otherwise indistinguishable
                  from one — same columns, same state vocabulary, and its progress reads
                  from a different axis. The kind is the one word that resolves it. */}
              {row.original.kind === 'update' && (
                <span className="ml-1">{t('templates:IMPORTS_VIEW.KIND.UPDATE')}</span>
              )}
              {row.original.kind === 'uninstall' && (
                <span className="ml-1">{t('templates:IMPORTS_VIEW.KIND.UNINSTALL')}</span>
              )}
            </span>
          </div>
        );
      },
      meta: { width: 280 },
    },
    {
      id: 'state',
      header: t('templates:IMPORTS_VIEW.COLUMNS.STATE'),
      cell: ({ row }) => <JobStatusPill state={row.original.state} level="job" />,
    },
    {
      id: 'progress',
      header: t('templates:IMPORTS_VIEW.COLUMNS.PROGRESS'),
      cell: ({ row }) => {
        // Read through `jobProgress` so an update counts the axis it writes. Reading
        // `counts.created` here reported "0 of 8" for every update, forever.
        const progress = progressFor(row.original);
        return (
          <span className="text-sm tabular-nums">
            {row.original.kind === 'update' || row.original.kind === 'uninstall'
              ? t('templates:JOB.PROGRESS_UPDATE', {
                  done: progress.done,
                  total: progress.total,
                })
              : t('templates:JOB.PROGRESS', {
                  created: progress.done,
                  total: progress.total,
                })}
            {progress.failed > 0 && (
              <span className="ml-2" style={{ color: 'var(--tier-danger-ink)' }}>
                {t('templates:JOB.FAILED_COUNT', { amount: progress.failed })}
              </span>
            )}
          </span>
        );
      },
    },
    {
      id: 'performedBy',
      header: t('templates:IMPORTS_VIEW.COLUMNS.PERFORMED_BY'),
      cell: ({ row }) => <ActorCell job={row.original} />,
    },
    {
      id: 'createdAt',
      header: t('templates:IMPORTS_VIEW.COLUMNS.CREATED'),
      cell: ({ row }) =>
        row.original.createdAt ? (
          // Localized to the user's locale and timezone — never raw ISO.
          <span className="text-text-secondary text-sm whitespace-nowrap">
            {formatDateTime(row.original.createdAt)}
          </span>
        ) : (
          <EmptyCell />
        ),
    },
    {
      id: '__actions',
      header: '',
      cell: () => null,
      meta: { align: 'right', ariaLabel: t('templates:IMPORTS_VIEW.COLUMNS.ACTIONS') },
    },
  ];
}
