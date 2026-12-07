/**
 * Face indexes table — data-grid column definitions (Req 7.1).
 *
 * slug, name, default badge, searchable, associated types, status, face count,
 * identity count, model version, created date. The trailing `__actions` column is a
 * placeholder — RowActions are injected by the grid when `rowActions` is passed.
 */

import { Shield } from 'lucide-react';
import { Chip } from '@/shared/components/ui/primitives';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import { formatDateTime } from '@/shared/utils';
import type { FaceIndex } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

function statusColor(status: string): 'success' | 'warning' | 'danger' | 'default' {
  if (status === 'active') return 'success';
  if (status === 'provisioning') return 'warning';
  if (status === 'erasing') return 'danger';
  return 'default';
}

function statusLabel(t: TFn, status: string): string {
  if (status === 'active') return t('FACE_INDEXES.STATUS.ACTIVE');
  if (status === 'provisioning') return t('FACE_INDEXES.STATUS.PROVISIONING');
  if (status === 'erasing') return t('FACE_INDEXES.STATUS.ERASING');
  return status;
}

export function buildFaceIndexColumns(
  t: TFn,
  typeLabel: (typeId: string) => string
): DataGridColumnDef<FaceIndex>[] {
  return [
    {
      id: 'displayName',
      accessorKey: 'displayName',
      header: t('FACE_INDEXES.COLUMNS.NAME'),
      cell: ({ row }) => (
        <span className="flex flex-col gap-0.5 min-w-0">
          <span className="flex items-center gap-2">
            <span className="font-medium text-[var(--color-text)] truncate">
              {row.original.displayName}
            </span>
            {row.original.isDefault && (
              <Chip size="sm" color="default">
                <Shield className="w-3 h-3 mr-1 inline" aria-hidden="true" />
                {t('FACE_INDEXES.DEFAULT')}
              </Chip>
            )}
          </span>
          <span className="font-mono text-xs text-[var(--color-text-secondary)]">
            {row.original.indexSlug}
          </span>
        </span>
      ),
    },
    {
      id: 'associatedEntityTypes',
      header: t('FACE_INDEXES.COLUMNS.ASSOCIATED_TYPES'),
      enableSorting: false,
      cell: ({ row }) =>
        row.original.isDefault ? (
          <span className="text-xs text-[var(--color-text-secondary)]">
            {t('FACE_INDEXES.DEFAULT_ROUTING')}
          </span>
        ) : row.original.associatedEntityTypes.length === 0 ? (
          <span className="text-xs text-[var(--color-text-secondary)]">—</span>
        ) : (
          <span className="flex flex-wrap gap-1">
            {row.original.associatedEntityTypes.map((typeId) => (
              <Chip key={typeId} size="sm" color="default">
                {typeLabel(typeId)}
              </Chip>
            ))}
          </span>
        ),
    },
    {
      id: 'searchable',
      accessorKey: 'searchable',
      header: t('FACE_INDEXES.COLUMNS.SEARCHABLE'),
      cell: ({ row }) => (
        <span className="text-sm text-[var(--color-text)]">
          {row.original.searchable
            ? t('FACE_INDEXES.SEARCHABLE_YES')
            : t('FACE_INDEXES.SEARCHABLE_NO')}
        </span>
      ),
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('FACE_INDEXES.COLUMNS.STATUS'),
      cell: ({ row }) => (
        <Chip size="sm" color={statusColor(row.original.status)}>
          {statusLabel(t, row.original.status)}
        </Chip>
      ),
    },
    {
      id: 'faceCount',
      accessorKey: 'faceCount',
      header: t('FACE_INDEXES.COLUMNS.FACES'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="text-sm tabular-nums text-[var(--color-text)]">
          {row.original.faceCount.toLocaleString()}
        </span>
      ),
    },
    {
      id: 'identityCount',
      accessorKey: 'identityCount',
      header: t('FACE_INDEXES.COLUMNS.IDENTITIES'),
      meta: { align: 'right' },
      cell: ({ row }) => (
        <span className="text-sm tabular-nums text-[var(--color-text)]">
          {row.original.identityCount.toLocaleString()}
          {row.original.identityCountCapped ? '+' : ''}
        </span>
      ),
    },
    {
      id: 'faceModelVersion',
      accessorKey: 'faceModelVersion',
      header: t('FACE_INDEXES.COLUMNS.MODEL'),
      cell: ({ row }) => (
        <span className="font-mono text-xs text-[var(--color-text-secondary)]">
          {row.original.faceModelVersion || '—'}
        </span>
      ),
    },
    {
      id: 'createdAt',
      accessorKey: 'createdAt',
      header: t('FACE_INDEXES.COLUMNS.CREATED'),
      cell: ({ row }) => (
        <span className="text-xs text-[var(--color-text-secondary)]">
          {row.original.createdAt ? formatDateTime(row.original.createdAt) : '—'}
        </span>
      ),
    },
    {
      id: '__actions',
      header: '',
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('FACE_INDEXES.COLUMNS.ACTIONS'), width: 120 },
      cell: () => null,
    },
  ];
}
