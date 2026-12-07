/**
 * Platform → Global Users.
 *
 * A platform-admin cross-tenant identity view: every user across ALL tenants,
 * each row showing which tenant they belong to. Backed by `GET /users/global`
 * (gated by `platform.users:list`; a tenant admin is denied by the platform
 * carve-out). Rendered with the shared DataGrid (read-only — no row actions),
 * matching the rest of the system's tables.
 */

import { createFileRoute } from '@tanstack/react-router';
import { useMemo } from 'react';
import { Users } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Spinner, Surface } from '@/shared/components/ui/primitives';
import {
  DataGrid,
  useDataGrid,
  useInfiniteListAdapter,
  type DataGridColumnDef,
} from '@/shared/components/ui/data-grid';
import { useGlobalUsersInfinite } from '@/features/users/api';
import type { UserSummary } from '@/features/users/types/users.types';

export const Route = createFileRoute('/_layout/platform/users')({
  component: GlobalUsersPage,
});

type GlobalUser = UserSummary & { tenantId?: string };

type TFn = (key: string, options?: Record<string, unknown>) => string;

function displayName(u: GlobalUser): string {
  return [u.givenName, u.familyName].filter(Boolean).join(' ') || u.email;
}

function buildGlobalUserColumns(t: TFn): DataGridColumnDef<GlobalUser>[] {
  return [
    {
      id: 'user',
      accessorFn: (u) => displayName(u),
      header: t('GLOBAL_USERS.COL_USER'),
      cell: ({ row }) => (
        <div className="flex flex-col">
          <span className="text-[var(--color-text)]">{displayName(row.original)}</span>
          <span className="text-xs text-[var(--color-text-secondary)]">{row.original.email}</span>
        </div>
      ),
    },
    {
      id: 'tenantId',
      accessorKey: 'tenantId',
      header: t('GLOBAL_USERS.COL_TENANT'),
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">{row.original.tenantId ?? '—'}</span>
      ),
    },
    {
      id: 'status',
      accessorKey: 'enabled',
      header: t('GLOBAL_USERS.COL_STATUS'),
      cell: ({ row }) => (
        <Badge variant={row.original.enabled ? 'success' : 'default'}>
          {row.original.enabled ? t('common:STATUS.ENABLED') : t('common:STATUS.DISABLED')}
        </Badge>
      ),
    },
  ];
}

function GlobalUsersPage() {
  const { t } = useI18n(['settings', 'common']);
  // Cursor-paginated: this page claims to list every user across every tenant, so
  // it must be able to reach past the first page rather than showing a note that
  // more exist with no way to load them.
  const query = useGlobalUsersInfinite({ pageSize: 50 });
  const server = useInfiniteListAdapter<GlobalUser>(query);

  const columns = useMemo(() => buildGlobalUserColumns(t), [t]);

  const grid = useDataGrid<GlobalUser>({
    gridId: 'platform.global-users',
    columns,
    getRowId: (u) => `${u.tenantId ?? ''}:${u.userId}`,
    server,
    // Virtualized from the first row and fetches the next page on scroll, so a
    // long cross-tenant list is one continuous scroller.
    virtualizationThreshold: 0,
    infiniteScroll: true,
    'aria-label': t('GLOBAL_USERS.TITLE'),
  });

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-2">
        <Users className="w-5 h-5 text-primary" aria-hidden="true" />
        <div>
          <h1 className="text-xl font-semibold text-text">{t('GLOBAL_USERS.TITLE')}</h1>
          <p className="text-sm text-text-secondary">{t('GLOBAL_USERS.SUBTITLE')}</p>
        </div>
      </div>

      {query.isLoading ? (
        <div className="flex items-center justify-center py-10">
          <Spinner size="sm" />
        </div>
      ) : query.isError ? (
        <p className="p-6 text-sm text-danger">{t('GLOBAL_USERS.ERROR')}</p>
      ) : (
        <Surface variant="card">
          <DataGrid controller={grid} />
        </Surface>
      )}
    </div>
  );
}
