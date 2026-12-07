/**
 * Columns for a block's majors.
 *
 * The status column carries the load-bearing distinction: only an `active` major is
 * pinnable, resolvable and accepts instance writes. A `draft` is editable and invisible to
 * consumers; a `deprecated` one still resolves but should not be newly pinned.
 */

import { Chip } from '@/shared/components/ui/primitives';
import { renderDateCell, type DataGridColumnDef } from '@/shared/components/ui/data-grid';

import type { BlockVersion, VersionStatus } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

const STATUS_VARIANT: Record<VersionStatus, 'default' | 'success' | 'warning'> = {
  draft: 'default',
  active: 'success',
  deprecated: 'warning',
  archived: 'default',
};

export function buildMajorColumns(t: TFn): DataGridColumnDef<BlockVersion>[] {
  return [
    {
      id: 'major',
      accessorKey: 'major',
      header: t('MAJORS.COLUMNS.MAJOR'),
      // Wide enough for the HEADER, not the value: `table-layout: fixed` clips the
      // header text rather than growing the column, so "Major" rendered as "MAJ…".
      meta: { width: 108 },
      cell: ({ row }) => (
        <span className="font-mono text-sm font-medium text-text">
          {t('MAJORS.MAJOR_LABEL', { major: row.original.major })}
        </span>
      ),
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('MAJORS.COLUMNS.STATUS'),
      meta: { align: 'center', width: 120 },
      cell: ({ row }) => (
        <Chip size="sm" variant={STATUS_VARIANT[row.original.status] ?? 'default'}>
          {t(`MAJORS.STATUS_${row.original.status.toUpperCase()}`)}
        </Chip>
      ),
    },
    {
      id: 'fields',
      header: t('MAJORS.COLUMNS.FIELDS'),
      enableSorting: false,
      meta: { width: 'minmax(12rem, 1.6fr)' },
      cell: ({ row }) => {
        const names = row.original.fields?.map((reference) => reference.name) ?? [];
        if (names.length === 0) {
          return <span className="text-xs text-text-secondary">—</span>;
        }
        const label = names.join(', ');
        return (
          <span className="truncate font-mono text-xs text-text-secondary" title={label}>
            {label}
          </span>
        );
      },
    },
    {
      id: 'granularity',
      header: t('MAJORS.COLUMNS.GRANULARITY'),
      enableSorting: false,
      meta: { align: 'center', width: 150 },
      cell: ({ row }) => {
        const policy = row.original.granularityPolicy;
        // `null` on an asset-plane major is correct and not a gap; on a segment major a
        // DISABLED policy is a real decision ("source grain is the retrieval grain") and
        // has to read differently from "nobody chose".
        if (!policy) return <span className="text-text-secondary">—</span>;
        if (!policy.enabled) {
          return (
            <Chip size="sm" variant="default" title={t('MAJORS.GRANULARITY_OFF_HINT')}>
              {t('MAJORS.GRANULARITY_OFF')}
            </Chip>
          );
        }
        // Seconds, because a target is authored in seconds even though the wire is ms.
        const target = Math.round(policy.targetDurationMs / 1000);
        const padding = Math.round(policy.phrasePaddingMs / 1000);
        return (
          <span
            className="font-mono text-xs text-text-secondary"
            title={t('MAJORS.GRANULARITY_ON_HINT', {
              target: policy.targetDurationMs,
              padding: policy.phrasePaddingMs,
            })}
          >
            {policy.phrasePaddingMs > 0
              ? t('MAJORS.GRANULARITY_SUMMARY_PADDED', { target, padding })
              : t('MAJORS.GRANULARITY_SUMMARY', { target })}
          </span>
        );
      },
    },
    {
      id: 'contentHash',
      accessorKey: 'contentHash',
      header: t('MAJORS.COLUMNS.HASH'),
      enableSorting: false,
      meta: { align: 'center', width: 110 },
      cell: ({ row }) => {
        const hash = row.original.contentHash;
        if (!hash) return <span className="text-text-secondary">—</span>;
        return (
          <span className="font-mono text-[11px] text-text-secondary" title={hash}>
            {hash.slice(0, 8)}
          </span>
        );
      },
    },
    {
      id: 'publishedAt',
      accessorKey: 'publishedAt',
      header: t('MAJORS.COLUMNS.PUBLISHED'),
      meta: { align: 'center', width: 150 },
      cell: ({ row }) => renderDateCell(row.original.publishedAt, 'text-xs'),
    },
    {
      id: '__actions',
      header: '',
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('MAJORS.COLUMNS.ACTIONS'), width: 64 },
      cell: () => null,
    },
  ];
}
