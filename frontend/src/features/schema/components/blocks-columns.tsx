/**
 * Columns for the Block catalog.
 *
 * The namespace leads rather than the display name, because the namespace IS the identity:
 * it is the generated mapping path, the grant vocabulary and the query key. It is
 * also the thing that cannot be renamed, so it is what an author has to recognise.
 *
 * Sortable columns declare `meta.sortField`, the key `GET /schemas/blocks?sort=` accepts
 * (`namespace`, `displayName`, `status`, `latestMajor`). Every other column derives as
 * unsortable, so no header offers an order the server cannot produce across the catalog.
 *
 * The VERSION column shows `resolvableMajor` — the major a new mount would resolve to —
 * rather than `latestMajor`, which reads as usable even when that major is archived or
 * still a draft. It still SORTS by `latestMajor`, the only version key the server orders by,
 * and shows the latest as a second line whenever the two differ.
 */

import { Chip } from '@/shared/components/ui/primitives';
import { renderDateCell, type DataGridColumnDef } from '@/shared/components/ui/data-grid';

import type { BlockStatus, SchemaBlock } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

const STATUS_VARIANT: Record<BlockStatus, 'success' | 'warning' | 'default'> = {
  active: 'success',
  deprecated: 'warning',
  archived: 'default',
};

export function buildBlockColumns(t: TFn): DataGridColumnDef<SchemaBlock>[] {
  return [
    {
      id: 'namespace',
      accessorKey: 'namespace',
      header: t('BLOCKS.COLUMNS.NAMESPACE'),
      meta: { width: 'minmax(12rem, 1.6fr)', sortField: 'namespace' },
      cell: ({ row }) => (
        <span
          className="truncate font-mono text-sm font-medium text-text"
          title={row.original.namespace}
        >
          {row.original.namespace}
        </span>
      ),
    },
    {
      id: 'displayName',
      accessorKey: 'displayName',
      header: t('BLOCKS.COLUMNS.DISPLAY_NAME'),
      meta: { width: 'minmax(6rem, 1.4fr)', sortField: 'displayName' },
      cell: ({ row }) => {
        const name = row.original.displayName;
        if (!name) return <span className="text-text-secondary">—</span>;
        return (
          <span className="truncate text-sm text-text" title={name}>
            {name}
          </span>
        );
      },
    },
    {
      id: 'plane',
      accessorKey: 'plane',
      header: t('BLOCKS.COLUMNS.PLANE'),
      meta: { align: 'center', width: 110 },
      cell: ({ row }) => (
        <Chip size="sm" variant={row.original.plane === 'segment' ? 'primary' : 'soft'}>
          {row.original.plane === 'segment' ? t('BLOCKS.PLANE_SEGMENT') : t('BLOCKS.PLANE_ASSET')}
        </Chip>
      ),
    },
    {
      id: 'latestMajor',
      accessorKey: 'latestMajor',
      header: t('BLOCKS.COLUMNS.VERSION'),
      meta: { align: 'center', width: 120, sortField: 'latestMajor' },
      cell: ({ row }) => {
        const { latestMajor, resolvableMajor } = row.original;
        if (!latestMajor) {
          return <span className="text-xs text-text-secondary">{t('BLOCKS.NO_MAJORS')}</span>;
        }
        // `undefined` only from a server that predates the field; fall back to the latest.
        const usable = resolvableMajor === undefined ? latestMajor : resolvableMajor;
        if (usable === null) {
          return (
            <Chip size="sm" variant="warning" title={t('BLOCKS.NO_USABLE_VERSION_HINT')}>
              {t('BLOCKS.NO_USABLE_VERSION')}
            </Chip>
          );
        }
        return (
          <div className="flex flex-col items-center">
            <span className="font-mono text-sm text-text">
              {t('BLOCKS.MAJOR_LABEL', { major: usable })}
            </span>
            {latestMajor !== usable && (
              <span className="font-mono text-[11px] text-text-secondary">
                {t('BLOCKS.LATEST_MAJOR_HINT', { major: latestMajor })}
              </span>
            )}
          </div>
        );
      },
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('BLOCKS.COLUMNS.STATUS'),
      meta: { align: 'center', width: 116, sortField: 'status' },
      cell: ({ row }) => (
        <Chip size="sm" variant={STATUS_VARIANT[row.original.status] ?? 'default'}>
          {t(`BLOCKS.STATUS_${row.original.status.toUpperCase()}`)}
        </Chip>
      ),
    },
    {
      id: 'extensionSlot',
      accessorKey: 'extensionSlot',
      header: t('BLOCKS.COLUMNS.EXTENSION'),
      meta: { align: 'center', width: 128 },
      cell: ({ row }) => {
        // Three states, and they are not interchangeable: a slot NAME means extensible
        // there, explicit null means SEALED, and neither reads as "unknown".
        const slot = row.original.extensionSlot;
        if (slot === null) {
          return (
            <Chip size="sm" variant="default" title={t('BLOCKS.SEALED_HINT')}>
              {t('BLOCKS.SEALED')}
            </Chip>
          );
        }
        return <span className="font-mono text-xs text-text-secondary">{slot}</span>;
      },
    },
    {
      id: 'origin',
      accessorKey: 'origin',
      header: t('BLOCKS.COLUMNS.ORIGIN'),
      meta: { align: 'center', width: 110 },
      cell: ({ row }) => (
        <Chip size="sm" variant={row.original.origin === 'system' ? 'accent' : 'soft'}>
          {row.original.origin === 'system' ? t('COMMON.PLATFORM') : t('COMMON.TENANT')}
        </Chip>
      ),
    },
    {
      id: 'updatedAt',
      accessorKey: 'updatedAt',
      header: t('BLOCKS.COLUMNS.UPDATED'),
      meta: { align: 'center', width: 132 },
      cell: ({ row }) => renderDateCell(row.original.updatedAt, 'text-xs'),
    },
    {
      id: '__actions',
      header: '',
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('BLOCKS.COLUMNS.ACTIONS'), width: 64 },
      cell: () => null, // RowActions are injected by the grid when provided.
    },
  ];
}
