/**
 * Teams table — data-grid column definitions.
 *
 * Cell rendering mirrors the previous hand-rolled `TeamsList` markup (same Chip
 * variants, same i18n keys, same `formatDate`).
 *
 * No column declares `meta.sortField`, so in server mode the grid derives every
 * column as unsortable — deliberately. `GET /teams` takes `pageSize`/`cursor`
 * plus `visibility`/`includeDeleted` and has no sort params, so a sort header
 * could only reorder the rows already loaded, which reads as "sorted" while
 * silently ignoring every team on a later page.
 *
 * Widths are explicit because the grid uses `table-layout: fixed`: Name takes the
 * flexible share and the rest are fixed, so counts and chips do not claim space
 * the team name needs.
 */

import { Chip } from '@/shared/components/ui/primitives';

import { renderDateCell } from '@/shared/components/ui/data-grid';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import type { Team } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/**
 * The Permission Sets column reads ONLY the authoritative `permissionSetCount`
 * that TeamsList folds into each row from `GET /permissions/teams/{id}/sets`.
 * There is no fallback to `assignedPermissionSets.length`: that field is the
 * team-table's own copy and can disagree with the permissions domain, so showing
 * it — even briefly, even only while the real count loads — puts a number on
 * screen that may be wrong. An em dash says "not known yet" instead.
 *
 * Threading the count through the row data (not a column closure) keeps the grid
 * reactive: react-table re-renders cells when row data changes.
 */
export function buildTeamColumns(t: TFn): DataGridColumnDef<Team>[] {
  return [
    {
      id: 'name',
      accessorKey: 'name',
      header: t('TEAMS.COLUMNS.NAME'),
      meta: { width: 'minmax(0, 2fr)' },
      cell: ({ row }) => (
        <span
          className="block truncate font-medium text-[var(--color-text)]"
          title={row.original.name}
        >
          {row.original.name}
        </span>
      ),
    },
    {
      id: 'memberCount',
      accessorKey: 'memberCount',
      header: t('TEAMS.COLUMNS.MEMBERS'),
      meta: { align: 'center', width: 110 },
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">{row.original.memberCount}</span>
      ),
    },
    {
      id: 'visibility',
      accessorKey: 'visibility',
      header: t('TEAMS.COLUMNS.VISIBILITY'),
      meta: { align: 'center', width: 120 },
      cell: ({ row }) => {
        const isPublic = row.original.visibility === 'public';
        return (
          <Chip size="sm" variant={isPublic ? 'primary' : 'warning'}>
            {isPublic ? t('TEAMS.VISIBILITY.PUBLIC') : t('TEAMS.VISIBILITY.PRIVATE')}
          </Chip>
        );
      },
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('TEAMS.COLUMNS.STATUS'),
      meta: { align: 'center', width: 110 },
      cell: ({ row }) => {
        const isActive = row.original.status === 'active';
        return (
          <Chip size="sm" variant={isActive ? 'success' : 'danger'}>
            {isActive ? t('common:STATUS.ACTIVE') : t('common:STATUS.DELETED')}
          </Chip>
        );
      },
    },
    {
      id: 'permissionSets',
      accessorFn: (team) => team.permissionSetCount,
      header: t('TEAMS.COLUMNS.PERMISSION_SETS'),
      meta: { align: 'center', width: 150 },
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">
          {row.original.permissionSetCount ?? '—'}
        </span>
      ),
    },
    {
      id: 'createdAt',
      accessorKey: 'createdAt',
      header: t('TEAMS.COLUMNS.CREATED'),
      meta: { align: 'center', width: 132 },
      cell: ({ row }) => renderDateCell(row.original.createdAt, 'text-xs'),
    },
    {
      id: '__actions',
      header: '',
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('TEAMS.COLUMNS.ACTIONS'), width: 64 },
      cell: () => null, // RowActions are injected by the grid when provided.
    },
  ];
}
