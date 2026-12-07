/**
 * Search indexes table — data-grid column definitions.
 *
 * Every header uses an `INDEXES.COLUMNS.*` key that already existed in both
 * locales before this page had a grid: NAME, TYPE, STATUS, STORAGE, CREATED,
 * UPDATED. Nothing new was invented, which is the tell that a grid was the
 * intended presentation all along and the card list was the deviation.
 *
 * `COLUMNS.DESCRIPTION` is the one added key, and it is added because the API
 * started returning the field: `SearchIndexSummary` withheld `description` until
 * the registry gained real per-index descriptions worth showing, so a description
 * column would previously have rendered an empty strip.
 *
 * No column declares `meta.sortField`. `GET /indexes/search-indexes` takes
 * `indexType`/`status`/`storageBackend` filters plus `limit`/`cursor` and has no
 * sort parameter, so a sort header could only reorder the rows already fetched —
 * which reads as "sorted" while ignoring every index on a later page. Same
 * reasoning as `teams-columns`.
 *
 * Widths are explicit because the grid uses `table-layout: fixed`: Name takes the
 * flexible share so chips and dates cannot claim space the index name needs.
 */

import { Braces, Search } from 'lucide-react';
import { Chip } from '@/shared/components/ui/primitives';
import type { ChipVariant } from '@/shared/components/ui/primitives/Chip';

import { renderDateCell } from '@/shared/components/ui/data-grid';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import type { ContentIndexState, IndexStatus, SearchIndex } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/** Status → chip colour. Carried over verbatim from the card list it replaces. */
const statusVariant: Record<IndexStatus, ChipVariant> = {
  active: 'success',
  pending: 'warning',
  creating: 'warning',
  failed: 'danger',
  deactivated: 'default',
  deleting: 'warning',
  deleted: 'default',
};

const statusLabel: Record<IndexStatus, string> = {
  active: 'INDEXES.STATUS.ACTIVE',
  pending: 'INDEXES.STATUS.PENDING',
  creating: 'INDEXES.STATUS.CREATING',
  failed: 'INDEXES.STATUS.FAILED',
  deactivated: 'INDEXES.STATUS.DEACTIVATED',
  deleting: 'INDEXES.STATUS.DELETING',
  deleted: 'INDEXES.STATUS.DELETED',
};

/**
 * Reconciler state → label key and chip colour. `status` is the coarse view every index
 * has; a content index also carries the reconciler's own state, which says WHY it is not
 * active yet (waiting on a schema read, refused for capacity) where `status` cannot.
 */
const stateLabel: Record<ContentIndexState, string> = {
  provisioning: 'INDEXES.STATE.PROVISIONING',
  'pending-schemas': 'INDEXES.STATE.PENDING_SCHEMAS',
  active: 'INDEXES.STATE.ACTIVE',
  'refused-capacity': 'INDEXES.STATE.REFUSED_CAPACITY',
  tombstoned: 'INDEXES.STATE.TOMBSTONED',
};

const stateVariant: Record<ContentIndexState, ChipVariant> = {
  provisioning: 'warning',
  'pending-schemas': 'warning',
  active: 'success',
  'refused-capacity': 'danger',
  tombstoned: 'default',
};

export function buildIndexColumns(t: TFn): DataGridColumnDef<SearchIndex>[] {
  return [
    {
      id: 'name',
      accessorKey: 'name',
      header: t('INDEXES.COLUMNS.NAME'),
      meta: { width: 'minmax(0, 2fr)' },
      // The System/Custom marker rides in the identity cell rather than taking a
      // column of its own: it is provenance of the row, and there is no
      // `COLUMNS.PROVISIONING` key to add one honestly.
      cell: ({ row }) => (
        <div className="flex min-w-0 items-center gap-2">
          <span
            className="block truncate font-medium text-[var(--color-text)]"
            title={row.original.name}
          >
            {row.original.name}
          </span>
          {row.original.isSystem && (
            <Chip size="sm" variant="primary">
              {t('INDEXES.TYPE.SYSTEM')}
            </Chip>
          )}
        </div>
      ),
    },
    {
      id: 'description',
      accessorKey: 'description',
      header: t('INDEXES.COLUMNS.DESCRIPTION'),
      meta: { width: 'minmax(0, 3fr)' },
      // The widest column, and the point of the page. A row identified only by
      // a physical index name tells an operator nothing about whether they should touch
      // it; "Moments — one document per transcript segment, chapter or speaker
      // turn" does. Truncated with the full text in `title` because a description
      // is a sentence and a grid row is one line.
      cell: ({ row }) =>
        row.original.description ? (
          <span
            className="block truncate text-[var(--color-text-secondary)]"
            title={row.original.description}
          >
            {row.original.description}
          </span>
        ) : (
          <span className="text-[var(--color-text-tertiary)]">—</span>
        ),
    },
    {
      id: 'indexType',
      accessorKey: 'indexType',
      header: t('INDEXES.COLUMNS.TYPE'),
      meta: { align: 'center', width: 130 },
      cell: ({ row }) => {
        const isKeyword = row.original.indexType === 'keyword';
        const Icon = isKeyword ? Braces : Search;
        return (
          <span className="inline-flex items-center gap-1.5 text-[var(--color-text-secondary)]">
            <Icon className="h-3.5 w-3.5" aria-hidden="true" />
            {isKeyword ? t('INDEXES.TYPE.KEYWORD') : t('INDEXES.TYPE.VECTOR')}
          </span>
        );
      },
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('INDEXES.COLUMNS.STATUS'),
      meta: { align: 'center', width: 120 },
      cell: ({ row }) => (
        <Chip size="sm" variant={statusVariant[row.original.status]}>
          {t(statusLabel[row.original.status])}
        </Chip>
      ),
    },
    {
      id: 'state',
      accessorKey: 'state',
      header: t('INDEXES.COLUMNS.STATE'),
      meta: { align: 'center', width: 150 },
      cell: ({ row }) => {
        const state = row.original.state;
        if (!state) {
          return <span className="text-[var(--color-text-tertiary)]">—</span>;
        }
        return (
          <Chip size="sm" variant={stateVariant[state] ?? 'default'}>
            {stateLabel[state] ? t(stateLabel[state]) : state}
          </Chip>
        );
      },
    },
    {
      id: 'storageBackend',
      accessorKey: 'storageBackend',
      header: t('INDEXES.COLUMNS.STORAGE'),
      meta: { align: 'center', width: 140 },
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">
          {row.original.storageBackend === 'opensearch'
            ? t('INDEXES.STORAGE.OPENSEARCH')
            : t('INDEXES.STORAGE.S3_VECTOR')}
        </span>
      ),
    },
    {
      id: 'createdAt',
      accessorKey: 'createdAt',
      header: t('INDEXES.COLUMNS.CREATED'),
      meta: { align: 'center', width: 132 },
      cell: ({ row }) => renderDateCell(row.original.createdAt, 'text-xs'),
    },
    {
      id: 'updatedAt',
      accessorKey: 'updatedAt',
      header: t('INDEXES.COLUMNS.UPDATED'),
      meta: { align: 'center', width: 132 },
      cell: ({ row }) => renderDateCell(row.original.updatedAt, 'text-xs'),
    },
  ];
}
