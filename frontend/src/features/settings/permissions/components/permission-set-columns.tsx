/**
 * Permission set list — data-grid column definitions.
 *
 * Cell rendering mirrors the previous hand-rolled `PermissionSetList` table;
 * accessors are added so the grid provides client-side sorting + global search
 * on the name/description columns.
 */

import { Chip } from '@/shared/components/ui/primitives';
import { renderDateCell } from '@/shared/components/ui/data-grid';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';

import { SYSTEM_PERMISSION_SET_IDS } from '../constants';
import { SystemSetBadge } from './SystemSetBadge';
import type { PermissionSet } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

function isSystemSet(ps: PermissionSet): boolean {
  return (SYSTEM_PERMISSION_SET_IDS as readonly string[]).includes(ps.permissionSetId);
}

export function buildPermissionSetColumns(t: TFn): DataGridColumnDef<PermissionSet>[] {
  return [
    {
      id: 'name',
      accessorKey: 'name',
      header: t('COLUMNS.NAME'),
      cell: ({ row }) => {
        const ps = row.original;
        return (
          <div className="flex items-center gap-2">
            <span className="font-medium text-[var(--color-text)]">{ps.name}</span>
            {isSystemSet(ps) && <SystemSetBadge />}
          </div>
        );
      },
    },
    {
      id: 'description',
      accessorKey: 'description',
      header: t('COLUMNS.DESCRIPTION'),
      cell: ({ row }) => (
        <span className="block max-w-xs truncate text-[var(--color-text-secondary)]">
          {row.original.description}
        </span>
      ),
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('COLUMNS.STATUS'),
      cell: ({ row }) => {
        const isActive = row.original.status === 'active';
        return (
          <Chip
            size="sm"
            className={isActive ? 'bg-success/15 text-success' : 'bg-warning/15 text-warning'}
          >
            {isActive ? t('common:STATUS.ACTIVE') : t('PERMISSION_SETS.ARCHIVED')}
          </Chip>
        );
      },
    },
    {
      id: 'updated',
      accessorKey: 'updatedAt',
      header: t('COLUMNS.UPDATED'),
      cell: ({ row }) => renderDateCell(row.original.updatedAt, 'text-xs'),
    },
    {
      id: '__actions',
      header: t('common:LABELS.ACTIONS'),
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('common:LABELS.ACTIONS') },
    },
  ];
}
