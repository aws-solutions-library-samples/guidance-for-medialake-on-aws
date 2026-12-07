/**
 * PermissionSetList
 *
 * Permission sets listing built on the shared data-grid
 * (`@/shared/components/ui/data-grid`): global search, kebab row-action menus,
 * and row-click navigation. The archived toggle stays a consumer-owned fetch
 * control in the toolbar (it is a fetch param, not a grid filter).
 *
 * Columns + cell rendering live in `permission-set-columns`. Action handlers
 * (copy/archive/restore/delete) — including the confirmation dialogs and the
 * async pre-delete team-assignment check — are owned here and wired into the
 * grid's `rowActions`.
 */

import { useState, useMemo, useCallback } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { Copy, Archive, RotateCcw, Trash2, Plus } from 'lucide-react';
import { Button, Surface, Switch, Dialog, Spinner, toast } from '@/shared/components/ui/primitives';
import { DataGrid, useDataGrid, type RowAction } from '@/shared/components/ui/data-grid';
import { logger } from '@/utils/logger';
import { PermissionGate, usePermission } from '@/authorization';
import { SYSTEM_PERMISSION_SET_IDS } from '../constants';
import {
  usePermissionSets,
  useDeletePermissionSet,
  useRestorePermissionSet,
  useCreatePermissionSet,
} from '../hooks/usePermissionSetHooks';
import { buildPermissionSetColumns } from './permission-set-columns';
import { CreatePermissionSetDialog } from './CreatePermissionSetDialog';
import { api, type ApiResponse } from '@/shared/api';
import type { PermissionSet, TeamAssignment } from '../types';

function isSystemSet(ps: PermissionSet): boolean {
  return (SYSTEM_PERMISSION_SET_IDS as readonly string[]).includes(ps.permissionSetId);
}

/**
 * Reduce a permissions map to its permit-only form: only granted (true)
 * capabilities. De-selected/`false` entries are dropped so a copied set never
 * carries a deny into the new set (absence means "not granted").
 */
function toGrantedOnly(permissions: Record<string, boolean>): Record<string, boolean> {
  const granted: Record<string, boolean> = {};
  for (const [key, value] of Object.entries(permissions)) {
    if (value) granted[key] = true;
  }
  return granted;
}

export function PermissionSetList() {
  const { t } = useI18n(['permissions', 'common']);
  const navigate = useNavigate();
  const [includeArchived, setIncludeArchived] = useState(false);
  const [isCreateOpen, setIsCreateOpen] = useState(false);
  // Confirmation is a single list-level dialog driven by the pending action.
  const [confirm, setConfirm] = useState<{
    action: 'archive' | 'delete';
    set: PermissionSet;
  } | null>(null);

  const { data: permissionSets, isLoading } = usePermissionSets({ includeArchived });
  const deletePS = useDeletePermissionSet();
  const restorePS = useRestorePermissionSet();
  const createPS = useCreatePermissionSet();

  const allSets = useMemo(
    () => (Array.isArray(permissionSets) ? permissionSets : []),
    [permissionSets]
  );

  const handleRowClick = useCallback(
    (ps: PermissionSet) => {
      navigate({
        to: '/settings/permissions/$permissionSetId',
        params: { permissionSetId: ps.permissionSetId },
      });
    },
    [navigate]
  );

  const handleCopy = useCallback(
    (ps: PermissionSet) => {
      createPS.mutate(
        {
          name: `${ps.name} (${t('common:ACTIONS.COPY')})`,
          description: ps.description,
          permissions: toGrantedOnly(ps.permissions),
        },
        {
          onSuccess: () => toast.success(t('PERMISSION_SETS.COPY_SUCCESS')),
          onError: () => toast.error(t('PERMISSION_SETS.COPY_ERROR')),
        }
      );
    },
    [createPS, t]
  );

  const handleArchive = useCallback(
    (ps: PermissionSet) => {
      // DELETE endpoint does soft-delete (archive)
      deletePS.mutate(ps.permissionSetId, {
        onSuccess: () => toast.success(t('PERMISSION_SETS.ARCHIVE_SUCCESS')),
        onError: () => toast.error(t('PERMISSION_SETS.ARCHIVE_ERROR')),
      });
    },
    [deletePS, t]
  );

  const handleRestore = useCallback(
    (ps: PermissionSet) => {
      restorePS.mutate(
        { id: ps.permissionSetId },
        {
          onSuccess: () => toast.success(t('PERMISSION_SETS.RESTORE_SUCCESS')),
          onError: () => toast.error(t('PERMISSION_SETS.RESTORE_ERROR')),
        }
      );
    },
    [restorePS, t]
  );

  const handleDelete = useCallback(
    async (ps: PermissionSet) => {
      // Check if teams are assigned before deleting
      try {
        const response = await api.get<ApiResponse<TeamAssignment[]>>(
          `permissions/${ps.permissionSetId}/teams`
        );
        const teams = response.data;
        if (teams && teams.length > 0) {
          toast.error(t('PERMISSION_SETS.DELETE_IN_USE', { count: teams.length }));
          return;
        }
      } catch (err) {
        logger.error('[PermissionSetList] Failed to check team assignments', { error: err });
        toast.error(t('common:ERRORS.GENERIC'));
        return;
      }

      deletePS.mutate(ps.permissionSetId, {
        onSuccess: () => toast.success(t('PERMISSION_SETS.DELETE_SUCCESS')),
        onError: () => toast.error(t('PERMISSION_SETS.DELETE_ERROR')),
      });
    },
    [deletePS, t]
  );

  const handleCreate = useCallback(
    (data: { name: string; description: string; copyFromId?: string }) => {
      const sourceSet = data.copyFromId
        ? allSets.find((s) => s.permissionSetId === data.copyFromId)
        : undefined;

      createPS.mutate(
        {
          name: data.name,
          description: data.description,
          permissions: sourceSet ? toGrantedOnly(sourceSet.permissions) : {},
        },
        {
          onSuccess: () => {
            setIsCreateOpen(false);
            toast.success(t('PERMISSION_SETS.CREATE_SUCCESS'));
          },
          onError: () => toast.error(t('PERMISSION_SETS.CREATE_ERROR')),
        }
      );
    },
    [createPS, allSets, t]
  );

  const columns = useMemo(() => buildPermissionSetColumns(t), [t]);

  const rowActions = useMemo<RowAction<PermissionSet>[]>(
    () => [
      {
        id: 'copy',
        label: t('common:ACTIONS.COPY'),
        icon: <Copy size={16} />,
        onAction: handleCopy,
      },
      {
        id: 'archive',
        label: t('PERMISSION_SETS.ARCHIVE'),
        icon: <Archive size={16} />,
        onAction: (ps) => setConfirm({ action: 'archive', set: ps }),
        isHidden: (ps) => isSystemSet(ps) || ps.status === 'archived',
      },
      {
        id: 'restore',
        label: t('PERMISSION_SETS.RESTORE'),
        icon: <RotateCcw size={16} />,
        onAction: handleRestore,
        isHidden: (ps) => isSystemSet(ps) || ps.status !== 'archived',
      },
      {
        id: 'delete',
        label: t('common:ACTIONS.DELETE'),
        icon: <Trash2 size={16} />,
        onAction: (ps) => setConfirm({ action: 'delete', set: ps }),
        variant: 'danger',
        isHidden: (ps) => isSystemSet(ps),
      },
    ],
    [t, handleCopy, handleRestore]
  );

  const { can } = usePermission();
  const grid = useDataGrid<PermissionSet>({
    gridId: 'settings.permissionSets',
    columns,
    getRowId: (r) => r.permissionSetId,
    data: allSets,
    isLoading,
    features: { globalFilter: true },
    // Gate row actions behind the manage permission — restores the old
    // <PermissionGate action="manage" subject="Permission"> around the menu.
    rowActions: can('manage', 'Permission') ? rowActions : undefined,
    rowActionsVariant: 'menu',
    onRowClick: handleRowClick,
    'aria-label': t('PERMISSION_SETS.TITLE'),
  });

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-24">
        <Spinner size="lg" />
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Toolbar — archived toggle is a consumer-owned fetch control. */}
      <div className="flex items-center justify-between gap-4">
        <Switch isSelected={includeArchived} onChange={setIncludeArchived}>
          <span className="text-sm text-[var(--color-text-secondary)]">
            {t('PERMISSION_SETS.SHOW_ARCHIVED')}
          </span>
        </Switch>

        <PermissionGate action="create" subject="Permission">
          <Button variant="primary" size="sm" onPress={() => setIsCreateOpen(true)}>
            <Plus className="w-4 h-4 mr-1" />
            {t('PERMISSION_SETS.CREATE')}
          </Button>
        </PermissionGate>
      </div>

      {/* Grid */}
      <Surface variant="card">
        <DataGrid controller={grid} />
      </Surface>

      {/* Shared confirmation dialog (archive / delete). */}
      <Dialog isOpen={confirm !== null} onClose={() => setConfirm(null)} size="sm">
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {confirm?.action === 'delete'
            ? t('common:CONFIRMATION.DELETE_TITLE')
            : t('PERMISSION_SETS.ARCHIVE_CONFIRM_TITLE')}
        </h2>
        <p className="mt-2 text-[var(--color-text-secondary)]">
          {confirm?.action === 'delete'
            ? t('common:CONFIRMATION.DELETE_MESSAGE')
            : t('PERMISSION_SETS.ARCHIVE_CONFIRM_MESSAGE', { name: confirm?.set.name ?? '' })}
        </p>
        <div className="flex justify-end gap-2 pt-4">
          <Button variant="ghost" onPress={() => setConfirm(null)}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant={confirm?.action === 'delete' ? 'danger' : 'primary'}
            onPress={() => {
              if (confirm?.action === 'delete') void handleDelete(confirm.set);
              else if (confirm?.action === 'archive') handleArchive(confirm.set);
              setConfirm(null);
            }}
          >
            {t('common:ACTIONS.CONFIRM')}
          </Button>
        </div>
      </Dialog>

      <CreatePermissionSetDialog
        isOpen={isCreateOpen}
        onClose={() => setIsCreateOpen(false)}
        onCreate={handleCreate}
        existingSets={allSets}
        isPending={createPS.isPending}
      />
    </div>
  );
}
