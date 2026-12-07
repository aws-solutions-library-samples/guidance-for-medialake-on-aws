/**
 * DashboardSwitcher Component
 *
 * Full Flow 4 management: dropdown menu listing personal dashboards with:
 * - Per-row quiet actions (Rename, Duplicate, Delete)
 * - Create dialog with starting-point selector (blank, copy current,
 *   from tenant-standard, from platform-default)
 * - Delete-current-default replacement prompt
 * - On create: invalidate active, seed draft, enter edit mode
 * - Inline 100-dashboard cap error
 */

import { useState, useCallback } from 'react';
import type { ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Button, Dialog, Menu, MenuSeparator } from '@/shared/components/ui/primitives';
import { ChevronDown, Plus, Pencil, Copy, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  useDashboards,
  useSetDefaultDashboard,
  useCreateDashboard,
  useUpdateDashboard,
  useDeleteDashboard,
  useTenantStandard,
  dashboardQueryKeys,
} from '../api';
import { useDashboardActions } from '../store/dashboardStore';
import type { ActiveDashboard, CreateDashboardInput, DashboardSourceType } from '../api/types';
import type { WidgetType } from '../types';

interface DashboardSwitcherProps {
  activeDashboard: ActiveDashboard;
  onDashboardSwitched?: () => void;
  /**
   * Rendered inside the trigger, between the dashboard name and the chevron —
   * the tier badge lives here so the chevron stays the last thing in the row.
   * With the badge outside the trigger the chevron sat between the name and the
   * badge, reading as if it belonged to the name rather than to the whole
   * control.
   */
  trailing?: ReactNode;
}

type StartingPoint = 'blank' | 'copy-current' | 'tenant-standard' | 'platform-default';

export function DashboardSwitcher({
  activeDashboard,
  onDashboardSwitched,
  trailing,
}: DashboardSwitcherProps) {
  const { t } = useI18n(['dashboard', 'common']);
  const queryClient = useQueryClient();
  const { data: dashboards } = useDashboards();
  const { data: tenantStandard } = useTenantStandard(false);
  const setDefault = useSetDefaultDashboard();
  const createDashboard = useCreateDashboard();
  const updateDashboard = useUpdateDashboard();
  const deleteDashboard = useDeleteDashboard();
  const actions = useDashboardActions();

  const [isCreateOpen, setIsCreateOpen] = useState(false);
  const [isDeleteOpen, setIsDeleteOpen] = useState(false);
  const [isRenameOpen, setIsRenameOpen] = useState(false);
  const [targetId, setTargetId] = useState<string | null>(null);
  const [targetName, setTargetName] = useState('');
  const [newName, setNewName] = useState('');
  const [startingPoint, setStartingPoint] = useState<StartingPoint>('blank');
  const [createError, setCreateError] = useState<string | null>(null);
  const [renameError, setRenameError] = useState<string | null>(null);
  const [deleteReplacementId, setDeleteReplacementId] = useState<string | null>(null);

  const isDeleteTarget = targetId === activeDashboard.dashboardId;

  const handleAction = useCallback(
    (key: string | number) => {
      const keyStr = String(key);
      if (keyStr === '__new__') {
        setNewName('');
        setStartingPoint('blank');
        setCreateError(null);
        setIsCreateOpen(true);
        return;
      }
      if (keyStr === activeDashboard.dashboardId) return;
      if (keyStr.startsWith('__action:')) return;
      setDefault.mutate(
        { id: keyStr },
        {
          onSuccess: () => onDashboardSwitched?.(),
        }
      );
    },
    [activeDashboard.dashboardId, setDefault, onDashboardSwitched]
  );

  const openRename = useCallback((dashboardId: string, name: string) => {
    setTargetId(dashboardId);
    setTargetName(name);
    setNewName(name);
    setRenameError(null);
    setIsRenameOpen(true);
  }, []);

  const openDuplicate = useCallback((dashboardId: string, name: string) => {
    setNewName(`${name} (copy)`);
    setStartingPoint('copy-current');
    setTargetId(dashboardId);
    setCreateError(null);
    setIsCreateOpen(true);
  }, []);

  const openDelete = useCallback(
    (dashboardId: string) => {
      setTargetId(dashboardId);
      setDeleteReplacementId(null);
      if (dashboardId === activeDashboard.dashboardId) {
        const otherDashboards = (dashboards ?? []).filter((d) => d.dashboardId !== dashboardId);
        if (otherDashboards.length > 0) {
          setDeleteReplacementId(otherDashboards[0].dashboardId);
        }
      }
      setIsDeleteOpen(true);
    },
    [activeDashboard.dashboardId, dashboards]
  );

  const handleCreate = useCallback(
    (input: CreateDashboardInput) => {
      setCreateError(null);
      createDashboard.mutate(input, {
        onSuccess: (newDashboard) => {
          setIsCreateOpen(false);
          setNewName('');

          void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
          void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.lists() });

          actions.enterEditMode({
            dashboardId: newDashboard.dashboardId,
            widgets: newDashboard.widgets.map(
              (w: { id: string; type: string; config?: Record<string, unknown> }) => ({
                id: w.id,
                type: w.type as WidgetType,
                config: w.config,
              })
            ),
            layouts: newDashboard.layouts,
            version: newDashboard.version,
          });

          onDashboardSwitched?.();
        },
        onError: (error) => {
          if (error.status === 400 || error.status === 422) {
            setCreateError(t('MANAGEMENT.LIMIT_REACHED'));
          }
        },
      });
    },
    [createDashboard, onDashboardSwitched, queryClient, actions, t]
  );

  const handleCreateSubmit = useCallback(() => {
    const name = newName.trim() || 'My Dashboard';
    let copyFrom: DashboardSourceType | string | undefined;

    if (startingPoint === 'tenant-standard') {
      copyFrom = 'tenant-standard';
    } else if (startingPoint === 'platform-default') {
      copyFrom = 'platform-default';
    } else if (startingPoint === 'copy-current' && targetId) {
      copyFrom = targetId;
    }

    handleCreate({ name, copyFrom, setDefault: true });
  }, [newName, startingPoint, targetId, handleCreate]);

  const handleRename = useCallback(() => {
    if (!targetId || !newName.trim()) return;
    setRenameError(null);
    // Optimistic-concurrency guard: use the TARGET dashboard's version — the
    // renamed row is not necessarily the active dashboard.
    const target = (dashboards ?? []).find((d) => d.dashboardId === targetId);
    const version =
      target?.version ??
      (targetId === activeDashboard.dashboardId ? activeDashboard.version : undefined);
    if (version === undefined) return;
    updateDashboard.mutate(
      { id: targetId, data: { name: newName.trim(), version } },
      {
        onSuccess: () => {
          setIsRenameOpen(false);
          void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
          void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.lists() });
        },
        onError: () => {
          setRenameError(t('MANAGEMENT.RENAME_FAILED'));
        },
      }
    );
  }, [
    targetId,
    newName,
    updateDashboard,
    dashboards,
    activeDashboard.dashboardId,
    activeDashboard.version,
    queryClient,
    t,
  ]);

  const handleDelete = useCallback(() => {
    if (!targetId) return;

    const isDefault = targetId === activeDashboard.dashboardId;

    deleteDashboard.mutate(targetId, {
      onSuccess: () => {
        setIsDeleteOpen(false);
        setTargetId(null);

        if (isDefault && deleteReplacementId) {
          setDefault.mutate({ id: deleteReplacementId });
        }

        void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
        void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.lists() });
      },
    });
  }, [
    targetId,
    deleteDashboard,
    activeDashboard.dashboardId,
    deleteReplacementId,
    setDefault,
    queryClient,
  ]);

  const hasTenantStandard = tenantStandard !== null && tenantStandard !== undefined;

  return (
    <>
      <Menu onAction={handleAction}>
        <Button variant="ghost" size="sm" className="gap-1.5 px-2 h-8 font-semibold text-text">
          <span>{activeDashboard.name}</span>
          {trailing}
          <ChevronDown className="w-3.5 h-3.5 text-text-secondary" />
        </Button>
        <Menu.Popover>
          <Menu.Menu aria-label={t('TITLE')}>
            {(dashboards ?? []).map((d) => (
              <Menu.Item key={d.dashboardId} id={d.dashboardId} textValue={d.name}>
                <span className="flex-1 truncate">{d.name}</span>
                {d.dashboardId === activeDashboard.dashboardId && (
                  <span className="text-primary text-xs">{'✓'}</span>
                )}
                <span className="flex items-center gap-0.5 ml-2 opacity-0 group-hover:opacity-100 transition-opacity">
                  <button
                    className="p-0.5 rounded hover:bg-surface-bg-hover text-text-secondary"
                    onClick={(e) => {
                      e.stopPropagation();
                      openRename(d.dashboardId, d.name);
                    }}
                    aria-label={t('MANAGEMENT.RENAME')}
                  >
                    <Pencil className="w-3 h-3" />
                  </button>
                  <button
                    className="p-0.5 rounded hover:bg-surface-bg-hover text-text-secondary"
                    onClick={(e) => {
                      e.stopPropagation();
                      openDuplicate(d.dashboardId, d.name);
                    }}
                    aria-label={t('MANAGEMENT.DUPLICATE')}
                  >
                    <Copy className="w-3 h-3" />
                  </button>
                  <button
                    className="p-0.5 rounded hover:bg-surface-bg-hover text-danger"
                    onClick={(e) => {
                      e.stopPropagation();
                      openDelete(d.dashboardId);
                    }}
                    aria-label={t('MANAGEMENT.DELETE_TITLE')}
                  >
                    <Trash2 className="w-3 h-3" />
                  </button>
                </span>
              </Menu.Item>
            ))}
            <MenuSeparator />
            <Menu.Item id="__new__">
              <Plus className="w-3.5 h-3.5 mr-1.5 text-primary" />
              <span className="text-primary">{t('MANAGEMENT.NEW_DASHBOARD')}</span>
            </Menu.Item>
          </Menu.Menu>
        </Menu.Popover>
      </Menu>

      {/* Create Dialog with starting-point selector. The Dialog primitive
          applies its own `p-6`, so these sections add NO horizontal padding —
          one padding box means the labels, inputs and buttons all line up with
          the panel's inner edge. */}
      <Dialog
        isOpen={isCreateOpen}
        onClose={() => setIsCreateOpen(false)}
        size="sm"
        aria-label={t('MANAGEMENT.NEW_DASHBOARD')}
      >
        <div className="flex flex-col gap-3">
          <h3 className="text-lg font-semibold">{t('MANAGEMENT.NEW_DASHBOARD')}</h3>
          <label className="text-sm text-text-secondary">{t('MANAGEMENT.NAME_LABEL')}</label>
          <input
            type="text"
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            className="w-full px-3 py-2 rounded-lg border border-border bg-surface text-text text-sm focus:outline-none focus:ring-2 focus:ring-primary/50"
            placeholder={t('MANAGEMENT.NAME_PLACEHOLDER')}
            autoFocus
          />

          <label className="text-sm text-text-secondary mt-2">
            {t('MANAGEMENT.STARTING_POINT')}
          </label>
          <div className="flex flex-col gap-1.5">
            <label className="flex items-center gap-2 text-sm cursor-pointer">
              <input
                type="radio"
                name="startingPoint"
                checked={startingPoint === 'blank'}
                onChange={() => setStartingPoint('blank')}
                className="accent-primary"
              />
              <span>{t('MANAGEMENT.START_BLANK')}</span>
            </label>
            <label className="flex items-center gap-2 text-sm cursor-pointer">
              <input
                type="radio"
                name="startingPoint"
                checked={startingPoint === 'copy-current'}
                onChange={() => {
                  setStartingPoint('copy-current');
                  setTargetId(activeDashboard.dashboardId);
                }}
                className="accent-primary"
              />
              <span>{t('MANAGEMENT.START_COPY')}</span>
            </label>
            {hasTenantStandard && (
              <label className="flex items-center gap-2 text-sm cursor-pointer">
                <input
                  type="radio"
                  name="startingPoint"
                  checked={startingPoint === 'tenant-standard'}
                  onChange={() => setStartingPoint('tenant-standard')}
                  className="accent-primary"
                />
                <span>{t('MANAGEMENT.START_TENANT_STANDARD')}</span>
              </label>
            )}
            <label className="flex items-center gap-2 text-sm cursor-pointer">
              <input
                type="radio"
                name="startingPoint"
                checked={startingPoint === 'platform-default'}
                onChange={() => setStartingPoint('platform-default')}
                className="accent-primary"
              />
              <span>{t('MANAGEMENT.START_PLATFORM_DEFAULT')}</span>
            </label>
          </div>

          {createError && <p className="text-sm text-danger">{createError}</p>}

          <div className="flex gap-3">
            <Button variant="ghost" onPress={() => setIsCreateOpen(false)} className="flex-1">
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="primary"
              onPress={handleCreateSubmit}
              isDisabled={!newName.trim() || createDashboard.isPending}
              className="flex-1"
            >
              {t('common:ACTIONS.CREATE')}
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Rename Dialog */}
      <Dialog
        isOpen={isRenameOpen}
        onClose={() => setIsRenameOpen(false)}
        size="sm"
        aria-label={t('MANAGEMENT.RENAME')}
      >
        <div className="flex flex-col gap-3">
          <h3 className="text-lg font-semibold">{t('MANAGEMENT.RENAME')}</h3>
          <label className="text-sm text-text-secondary">{t('MANAGEMENT.NAME_LABEL')}</label>
          <input
            type="text"
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            className="w-full px-3 py-2 rounded-lg border border-border bg-surface text-text text-sm focus:outline-none focus:ring-2 focus:ring-primary/50"
            placeholder={targetName}
            autoFocus
          />
          {renameError && <p className="text-sm text-danger">{renameError}</p>}
          <div className="flex gap-3">
            <Button variant="ghost" onPress={() => setIsRenameOpen(false)} className="flex-1">
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="primary"
              onPress={handleRename}
              isDisabled={!newName.trim() || updateDashboard.isPending}
              className="flex-1"
            >
              {t('common:ACTIONS.SAVE')}
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Delete Confirmation — with replacement prompt if deleting current default */}
      <Dialog
        isOpen={isDeleteOpen}
        onClose={() => setIsDeleteOpen(false)}
        size="sm"
        aria-label={
          isDeleteTarget ? t('MANAGEMENT.DELETE_DEFAULT_TITLE') : t('MANAGEMENT.DELETE_TITLE')
        }
      >
        <div className="flex flex-col gap-3">
          <h3 className="text-lg font-semibold">
            {isDeleteTarget ? t('MANAGEMENT.DELETE_DEFAULT_TITLE') : t('MANAGEMENT.DELETE_TITLE')}
          </h3>
          <p className="text-sm text-text-secondary">
            {isDeleteTarget
              ? t('MANAGEMENT.DELETE_DEFAULT_CONFIRM')
              : t('MANAGEMENT.DELETE_CONFIRM')}
          </p>

          {isDeleteTarget &&
            (dashboards ?? []).filter((d) => d.dashboardId !== targetId).length > 0 && (
              <div className="flex flex-col gap-1.5">
                {(dashboards ?? [])
                  .filter((d) => d.dashboardId !== targetId)
                  .map((d) => (
                    <label
                      key={d.dashboardId}
                      className="flex items-center gap-2 text-sm cursor-pointer"
                    >
                      <input
                        type="radio"
                        name="replacement"
                        checked={deleteReplacementId === d.dashboardId}
                        onChange={() => setDeleteReplacementId(d.dashboardId)}
                        className="accent-primary"
                      />
                      <span>{d.name}</span>
                      <span className="text-xs text-text-secondary">
                        {t('MANAGEMENT.SET_AS_DEFAULT')}
                      </span>
                    </label>
                  ))}
                <label className="flex items-center gap-2 text-sm cursor-pointer">
                  <input
                    type="radio"
                    name="replacement"
                    checked={deleteReplacementId === null}
                    onChange={() => setDeleteReplacementId(null)}
                    className="accent-primary"
                  />
                  <span>{t('MANAGEMENT.NO_DEFAULT')}</span>
                </label>
              </div>
            )}

          <div className="flex gap-3">
            <Button variant="ghost" onPress={() => setIsDeleteOpen(false)} className="flex-1">
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="danger"
              onPress={handleDelete}
              isDisabled={deleteDashboard.isPending}
              className="flex-1"
            >
              {t('common:ACTIONS.DELETE')}
            </Button>
          </div>
        </div>
      </Dialog>
    </>
  );
}
