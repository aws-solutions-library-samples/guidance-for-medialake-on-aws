/**
 * Tenants table — data-grid column definitions.
 *
 * Mirrors the previous TenantCard markup (same Chip colors + status labels +
 * default badge) as sortable grid columns. The trailing `__actions` column is a
 * placeholder — RowActions are injected by the grid when `rowActions` is passed.
 */

import { Shield } from 'lucide-react';
import { Chip } from '@/shared/components/ui/primitives';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import type { Tenant } from '@/features/tenants/types';

type TFn = (key: string, options?: Record<string, unknown>) => string;

function statusColor(status: Tenant['status']): 'success' | 'warning' | 'danger' {
  if (status === 'active') return 'success';
  if (status === 'suspended' || status === 'provisioning') return 'warning';
  return 'danger';
}

function statusLabel(t: TFn, status: Tenant['status']): string {
  if (status === 'active') return t('TENANTS.STATUS_ACTIVE');
  if (status === 'suspended') return t('TENANTS.STATUS_SUSPENDED');
  if (status === 'provisioning') return t('TENANTS.STATUS_PROVISIONING');
  return t('TENANTS.STATUS_INACTIVE');
}

export function buildTenantColumns(t: TFn): DataGridColumnDef<Tenant>[] {
  return [
    {
      id: 'name',
      accessorKey: 'name',
      header: t('TENANTS.COLUMNS.NAME'),
      cell: ({ row }) => (
        <span className="flex items-center gap-2">
          <span className="font-medium text-[var(--color-text)] truncate">{row.original.name}</span>
          {row.original.isDefault && (
            <Chip size="sm" color="default">
              <Shield className="w-3 h-3 mr-1 inline" />
              {t('TENANTS.DEFAULT_TENANT')}
            </Chip>
          )}
        </span>
      ),
    },
    {
      id: 'tenantId',
      accessorKey: 'tenantId',
      header: t('TENANTS.COLUMNS.TENANT_ID'),
      cell: ({ row }) => (
        <span className="font-mono text-xs text-[var(--color-text-secondary)]">
          {row.original.tenantId}
        </span>
      ),
    },
    {
      id: 'status',
      accessorKey: 'status',
      header: t('TENANTS.COLUMNS.STATUS'),
      cell: ({ row }) => (
        <Chip size="sm" color={statusColor(row.original.status)}>
          {statusLabel(t, row.original.status)}
        </Chip>
      ),
    },
    {
      id: '__actions',
      header: '',
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('TENANTS.COLUMNS.ACTIONS'), width: 160 },
      cell: () => null, // RowActions injected by the grid when provided.
    },
  ];
}
