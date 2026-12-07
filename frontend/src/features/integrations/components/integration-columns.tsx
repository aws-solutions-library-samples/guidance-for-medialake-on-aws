/**
 * Integrations table — data-grid column definitions.
 *
 * Cell rendering mirrors the previous hand-rolled `IntegrationsTable`; accessors
 * are added so the grid provides client-side sorting on the data columns. The
 * Badge color maps + i18n key lookups are kept identical to the old table.
 */

import { bandLabelKey, resolveBand } from '@/shared/types/health';
import { Badge } from '@/shared/components/ui/primitives';
import type { BadgeVariant } from '@/shared/components/ui/primitives/Badge';
import { renderDateCell } from '@/shared/components/ui/data-grid';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';

import type { Integration } from '../types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

// Mirrors the old `getStatusVariant` exactly.
function getStatusVariant(status: string): BadgeVariant {
  switch (status) {
    case 'active':
      return 'success';
    case 'failed':
    case 'revoked':
    case 'deleted':
      return 'danger';
    case 'expired':
    case 'rotating':
      return 'warning';
    default:
      return 'default';
  }
}

// Mirrors the old `getHealthVariant` exactly.
function getHealthVariant(health: string): BadgeVariant {
  switch (health) {
    case 'healthy':
      return 'success';
    case 'degraded':
      return 'warning';
    case 'error':
      return 'danger';
    default:
      return 'default';
  }
}

export function buildIntegrationColumns(t: TFn): DataGridColumnDef<Integration>[] {
  return [
    {
      id: 'name',
      accessorFn: (r) => r.displayName || r.name,
      header: t('COLUMNS.NAME'),
      cell: ({ row }) => {
        const r = row.original;
        return (
          <span className="font-medium text-[var(--color-text)]">{r.displayName || r.name}</span>
        );
      },
    },
    {
      id: 'type',
      accessorKey: 'type',
      header: t('COLUMNS.TYPE'),
      enableSorting: false,
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">
          {t(`TYPES.${row.original.type.toUpperCase()}`)}
        </span>
      ),
    },
    {
      id: 'provider',
      accessorKey: 'provider',
      header: t('COLUMNS.PROVIDER'),
      enableSorting: false,
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">{row.original.provider || '—'}</span>
      ),
    },
    {
      id: 'authMethod',
      accessorKey: 'authMethod',
      header: t('COLUMNS.AUTH_METHOD'),
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">
          {t(`AUTH_METHODS.${row.original.authMethod.toUpperCase()}`)}
        </span>
      ),
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('COLUMNS.STATUS'),
      cell: ({ row }) => (
        <Badge variant={getStatusVariant(row.original.status)}>
          {t(`STATUS.${row.original.status.toUpperCase()}`)}
        </Badge>
      ),
    },
    {
      id: 'health',
      accessorFn: (r) => r.health.status,
      header: t('COLUMNS.HEALTH'),
      enableSorting: false,
      cell: ({ row }) => (
        <Badge variant={getHealthVariant(row.original.health.status)}>
          {t(`common:HEALTH.BAND.${bandLabelKey(resolveBand(row.original.health.status))}`)}
        </Badge>
      ),
    },
    {
      id: 'updatedAt',
      accessorKey: 'updatedAt',
      header: t('COLUMNS.LAST_UPDATED'),
      cell: ({ row }) => renderDateCell(row.original.updatedAt, 'text-xs'),
    },
  ];
}
