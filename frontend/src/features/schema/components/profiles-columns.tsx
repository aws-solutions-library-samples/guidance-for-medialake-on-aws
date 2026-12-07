/**
 * Columns for the Profile list.
 *
 * The mount count leads after the name because a profile with no mounts binds nothing — it
 * is a valid record and a useless one, and that has to be visible without opening it.
 *
 * The axis binding is shown as `axisId = axisValue` rather than two columns: it is read as
 * one fact ("this profile applies when mediaType is video"), and it is also the thing that
 * cannot be edited afterwards, because a different binding is a different profile.
 */

import { Chip } from '@/shared/components/ui/primitives';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';

import type { SchemaProfile } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

export function buildProfileColumns(t: TFn): DataGridColumnDef<SchemaProfile>[] {
  return [
    {
      id: 'displayName',
      accessorFn: (profile) => profile.displayName || profile.profileId,
      header: t('PROFILES.COLUMNS.NAME'),
      meta: { width: 'minmax(14rem, 1.8fr)', sortField: 'displayName' },
      cell: ({ row }) => {
        const profile = row.original;
        const label = profile.displayName || profile.profileId;
        return (
          <div className="flex min-w-0 flex-col">
            <span className="truncate font-medium text-text" title={label}>
              {label}
            </span>
            <span
              className="truncate font-mono text-[11px] text-text-secondary"
              title={profile.profileId}
            >
              {profile.profileId}
            </span>
          </div>
        );
      },
    },
    {
      // Its own column, hidden by default, so the list can be ORDERED by id
      // (`sort=profileId`); the name cell above already shows it as a second line.
      id: 'profileId',
      accessorKey: 'profileId',
      header: t('PROFILES.COLUMNS.ID'),
      meta: { width: 300, sortField: 'profileId' },
      cell: ({ row }) => (
        <span
          className="truncate font-mono text-xs text-text-secondary"
          title={row.original.profileId}
        >
          {row.original.profileId}
        </span>
      ),
    },
    {
      id: 'mounts',
      header: t('PROFILES.COLUMNS.MOUNTS'),
      enableSorting: false,
      meta: { align: 'center', width: 110 },
      cell: ({ row }) => {
        const count = row.original.mounts?.length ?? 0;
        if (count === 0) {
          return (
            <Chip size="sm" variant="warning" title={t('PROFILES.NO_MOUNTS_HINT')}>
              {t('PROFILES.NO_MOUNTS')}
            </Chip>
          );
        }
        return <span className="text-sm text-text">{t('PROFILES.MOUNT_COUNT', { count })}</span>;
      },
    },
    {
      id: 'axis',
      header: t('PROFILES.COLUMNS.AXIS'),
      enableSorting: false,
      meta: { width: 'minmax(10rem, 1.2fr)' },
      cell: ({ row }) => {
        const { axisId, axisValue } = row.original;
        if (!axisId) {
          return <span className="text-xs text-text-secondary">{t('PROFILES.NO_AXIS')}</span>;
        }
        // The VALUE leads and the axis id is a tooltip, because the id is an opaque
        // `axs-…uuid` that is identical across every profile on one axis — rendering it first
        // spent the whole column on a constant and truncated away `video` / `audio`, the only
        // part that says which profile this is.
        return (
          <div className="flex min-w-0 flex-col" title={`${axisId} = ${axisValue ?? ''}`}>
            <span className="truncate font-mono text-xs text-text">{axisValue || '—'}</span>
            <span className="truncate font-mono text-[10px] text-text-secondary">{axisId}</span>
          </div>
        );
      },
    },
    {
      id: 'assignment',
      accessorKey: 'assignment',
      header: t('PROFILES.COLUMNS.ASSIGNMENT'),
      meta: { align: 'center', width: 124 },
      cell: ({ row }) => (
        <Chip size="sm" variant={row.original.assignment === 'derived' ? 'primary' : 'soft'}>
          {row.original.assignment === 'derived'
            ? t('PROFILES.ASSIGNMENT_DERIVED')
            : t('PROFILES.ASSIGNMENT_ASSERTED')}
        </Chip>
      ),
    },
    {
      id: 'origin',
      accessorKey: 'origin',
      header: t('PROFILES.COLUMNS.ORIGIN'),
      meta: { align: 'center', width: 110 },
      cell: ({ row }) => (
        <Chip size="sm" variant={row.original.origin === 'system' ? 'accent' : 'soft'}>
          {row.original.origin === 'system' ? t('COMMON.PLATFORM') : t('COMMON.TENANT')}
        </Chip>
      ),
    },
    {
      id: 'revision',
      accessorKey: 'revision',
      header: t('PROFILES.COLUMNS.REVISION'),
      meta: { align: 'center', width: 100 },
      cell: ({ row }) => (
        <span className="font-mono text-xs text-text-secondary">{row.original.revision}</span>
      ),
    },
    {
      id: '__actions',
      header: '',
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('PROFILES.COLUMNS.ACTIONS'), width: 64 },
      cell: () => null,
    },
  ];
}
