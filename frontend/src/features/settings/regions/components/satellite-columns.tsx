/**
 * Satellite regions — data-grid column definitions + grid sub-component.
 *
 * Cell rendering mirrors the previous hand-rolled satellite rows in
 * `RegionsListPage` (bold region name + region code, type label, status badge,
 * layer/artifact sync badges) plus a trailing `__actions` column. The singleton
 * primary region is intentionally NOT part of this grid — it is rendered as a
 * bespoke static strip above the grid by `RegionsListPage`.
 *
 * `SatelliteRegionsGrid` is purely presentational: it takes the satellite list
 * plus `onSync` / `onUpdate` / `onDecommission` callbacks. The owning page wires
 * those to the existing mutations + confirmation dialogs, so this component has
 * no data-fetching dependencies and renders cleanly in isolation.
 */

import { useMemo } from 'react';
import { RefreshCw, Settings2, Trash2 } from 'lucide-react';
import {
  DataGrid,
  useDataGrid,
  type DataGridColumnDef,
  type RowAction,
} from '@/shared/components/ui/data-grid';
import { Badge, Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { SatelliteRecord, SatelliteStatus, SyncStatus } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

// Badge variant helpers (mirror the old RegionsListPage rendering exactly)

type BadgeVariant = 'success' | 'warning' | 'danger' | 'primary' | 'default';

export function statusBadgeVariant(status: SatelliteStatus | 'active'): BadgeVariant {
  switch (status) {
    case 'active':
      return 'success';
    case 'provisioning':
    case 'validating':
    case 'pending':
      return 'primary';
    case 'degraded':
    case 'decommissioning':
      return 'warning';
    case 'failed':
    case 'decommissioned':
      return 'danger';
    default:
      return 'default';
  }
}

export function syncBadgeVariant(status: SyncStatus): BadgeVariant {
  switch (status) {
    case 'current':
      return 'success';
    case 'syncing':
      return 'primary';
    case 'stale':
      return 'warning';
    case 'failed':
      return 'danger';
    default:
      return 'default';
  }
}

// Label key helpers

function getStatusKey(status: SatelliteStatus | 'active'): string {
  return `REGIONS.STATUS.${(status ?? 'active').toUpperCase()}`;
}

function getSyncStatusKey(status: SyncStatus): string {
  return `REGIONS.SYNC_STATUS.${(status ?? 'unknown').toUpperCase()}`;
}

function getTypeKey(type: string): string {
  return `REGIONS.TYPE.${(type ?? 'unknown').toUpperCase().replace(/-/g, '_')}`;
}

/** Cross-account satellites are the only ones whose regions can be updated. */
export function isCrossAccountSatellite(sat: SatelliteRecord): boolean {
  return sat.type === 'cross-account-same-region' || sat.type === 'cross-account-cross-region';
}

// Columns

export function buildSatelliteColumns(t: TFn): DataGridColumnDef<SatelliteRecord>[] {
  return [
    {
      id: 'region',
      accessorFn: (r) => r.displayName,
      header: t('REGIONS.COLUMNS.REGION'),
      cell: ({ row }) => {
        const sat = row.original;
        return (
          <div>
            <span className="font-medium text-[var(--color-text)]">{sat.displayName}</span>
            <br />
            <span className="text-xs text-[var(--color-text-secondary)]">{sat.region}</span>
          </div>
        );
      },
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('REGIONS.COLUMNS.STATUS'),
      cell: ({ row }) => (
        <Badge variant={statusBadgeVariant(row.original.status)}>
          {t(getStatusKey(row.original.status))}
        </Badge>
      ),
    },
    {
      id: 'type',
      accessorKey: 'type',
      header: t('REGIONS.COLUMNS.TYPE'),
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">
          {t(getTypeKey(row.original.type))}
        </span>
      ),
    },
    {
      id: 'connectors',
      accessorKey: 'activeConnectors',
      header: t('REGIONS.COLUMNS.CONNECTORS'),
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">{row.original.activeConnectors}</span>
      ),
    },
    {
      id: 'pipelines',
      accessorKey: 'activePipelines',
      header: t('REGIONS.COLUMNS.PIPELINES'),
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">{row.original.activePipelines}</span>
      ),
    },
    {
      id: 'layerSync',
      accessorKey: 'layerSyncStatus',
      header: t('REGIONS.COLUMNS.LAYER_SYNC'),
      cell: ({ row }) => (
        <Badge variant={syncBadgeVariant(row.original.layerSyncStatus)}>
          {t(getSyncStatusKey(row.original.layerSyncStatus))}
        </Badge>
      ),
    },
    {
      id: 'artifactSync',
      accessorKey: 'artifactSyncStatus',
      header: t('REGIONS.COLUMNS.ARTIFACT_SYNC'),
      cell: ({ row }) => (
        <Badge variant={syncBadgeVariant(row.original.artifactSyncStatus)}>
          {t(getSyncStatusKey(row.original.artifactSyncStatus))}
        </Badge>
      ),
    },
    {
      id: '__actions',
      header: t('REGIONS.COLUMNS.ACTIONS'),
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('REGIONS.COLUMNS.ACTIONS') },
    },
  ];
}

// Grid sub-component

interface SatelliteRegionsGridProps {
  satellites: SatelliteRecord[];
  onSync: (sat: SatelliteRecord) => void;
  onUpdate: (sat: SatelliteRecord) => void;
  onDecommission: (sat: SatelliteRecord) => void;
}

export function SatelliteRegionsGrid({
  satellites,
  onSync,
  onUpdate,
  onDecommission,
}: SatelliteRegionsGridProps) {
  const { t } = useI18n('settings');

  const columns = useMemo(() => buildSatelliteColumns(t), [t]);

  const rowActions = useMemo<RowAction<SatelliteRecord>[]>(
    () => [
      {
        id: 'sync',
        label: t('REGIONS.SYNC'),
        icon: <RefreshCw size={16} />,
        onAction: onSync,
      },
      {
        id: 'update',
        label: t('REGIONS.CROSS_ACCOUNT.UPDATE_REGIONS'),
        icon: <Settings2 size={16} />,
        onAction: onUpdate,
        // Mirror the old SatelliteActions predicate: Update Regions only for
        // cross-account satellites (same-account has nothing to update).
        isHidden: (sat) => !isCrossAccountSatellite(sat) || !sat.accountId,
      },
      {
        id: 'decommission',
        label: t('REGIONS.DECOMMISSION'),
        icon: <Trash2 size={16} />,
        onAction: onDecommission,
        variant: 'danger',
      },
    ],
    [t, onSync, onUpdate, onDecommission]
  );

  const grid = useDataGrid<SatelliteRecord>({
    gridId: 'settings.regions.satellites',
    columns,
    getRowId: (r) => r.id,
    data: satellites,
    rowActions,
    rowActionsVariant: 'menu',
    'aria-label': t('REGIONS.SATELLITES_ARIA'),
  });

  return (
    <Surface variant="card">
      <DataGrid controller={grid} />
    </Surface>
  );
}
