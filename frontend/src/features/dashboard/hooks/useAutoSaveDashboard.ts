/**
 * Auto-Save Dashboard Hook
 *
 * Debounced save (500ms) of the edit draft via PUT /dashboards/{id}.
 * Only saves after an actual mutation (isDirty gate). When the active
 * dashboard is governance-tier (source !== 'user'), performs copy-on-write
 * on the first save — creating a personal copy, then saving the draft
 * against the new personal dashboard. On COW 409 (concurrent copy), refetches
 * active and reapplies the pending edits to the winning personal dashboard.
 */

import { useCallback, useEffect, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { api, ApiError, type ApiResponse } from '@/shared/api';
import { useAuthUser } from '@/features/auth';
import { logger } from '@/utils/logger';
import { useDashboardActions, useDraft, useIsDirty, useSaveStatus } from '../store/dashboardStore';
import { dashboardQueryKeys } from '../api/keys';
import { useActiveDashboard } from '../api/hooks';
import type { ActiveDashboard, Dashboard } from '../api/types';
import type { WidgetType } from '../types';

const DEBOUNCE_MS = 500;
const HTTP_CONFLICT = 409;

export function useAutoSaveDashboard(): { retry: () => void } {
  const draft = useDraft();
  const isDirty = useIsDirty();
  const saveStatus = useSaveStatus();
  const actions = useDashboardActions();
  const queryClient = useQueryClient();
  const user = useAuthUser();
  const userId = user?.id ?? '';
  const tenantId = user?.tenantId ?? '';
  const { data: activeDashboard } = useActiveDashboard();

  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const isSavingRef = useRef(false);
  // An edit (or retry) asked for a save while one was in flight.
  const saveRequestedRef = useRef(false);
  const cowCompletedRef = useRef(false);
  const draftRef = useRef(draft);
  const saveStatusRef = useRef(saveStatus);
  const activeDashboardRef = useRef(activeDashboard);
  // Latest values for the callbacks below. Declared before the effects that read them, so
  // they are current by the time those run.
  useEffect(() => {
    draftRef.current = draft;
    saveStatusRef.current = saveStatus;
    activeDashboardRef.current = activeDashboard;
  });

  const performCow = useCallback(async (): Promise<Dashboard | null> => {
    const active = activeDashboardRef.current;
    if (!active || active.source === 'user') return null;

    try {
      const response = await api.post<ApiResponse<Dashboard>>('dashboards', {
        name: 'My Dashboard',
        copyFrom: active.source,
        setDefault: true,
      });
      return response.data;
    } catch (error: unknown) {
      if (ApiError.isApiError(error) && error.status === HTTP_CONFLICT) {
        logger.warn('[Dashboard] COW conflict — another device created a copy first');
        await queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
        const fresh = queryClient.getQueryData<ActiveDashboard>(
          dashboardQueryKeys.active(userId, tenantId)
        );
        if (fresh && fresh.source === 'user') {
          return {
            dashboardId: fresh.dashboardId,
            name: fresh.name,
            widgets: fresh.widgets,
            layouts: fresh.layouts,
            version: fresh.version,
          } as Dashboard;
        }
      }
      throw error;
    }
  }, [queryClient, userId, tenantId]);

  const performSaveRef = useRef<() => Promise<void>>(async () => {});

  const performSave = useCallback(async () => {
    const currentDraft = draftRef.current;
    if (!currentDraft) return;
    if (isSavingRef.current) {
      // A save is in flight; its completion handler re-runs us with whatever
      // the draft is by then, so the edit that got us here is not lost.
      saveRequestedRef.current = true;
      return;
    }

    isSavingRef.current = true;
    saveRequestedRef.current = false;
    let rerun = false;
    actions.setSaveStatus('saving');

    try {
      // What this save persists. Starts as the current draft; re-read after any
      // await that precedes the PUT (see the COW branch).
      let snapshot = currentDraft;
      let targetDashboardId = currentDraft.dashboardId;
      let targetVersion = currentDraft.version;

      const active = activeDashboardRef.current;
      const needsCow = active && active.source !== 'user' && !cowCompletedRef.current;

      if (needsCow) {
        const newDashboard = await performCow();
        if (newDashboard) {
          targetDashboardId = newDashboard.dashboardId;
          targetVersion = newDashboard.version;
          cowCompletedRef.current = true;

          // Re-point whatever the draft is NOW (the user may have edited during
          // the POST) at the new dashboard; never the snapshot.
          snapshot = {
            ...(draftRef.current ?? snapshot),
            dashboardId: targetDashboardId,
            version: targetVersion,
          };
          actions.replaceDraft(snapshot);
          // Keep the ref coherent before the next render re-syncs it.
          draftRef.current = snapshot;

          void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
          void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.lists() });

          logger.info('[Dashboard] Copy-on-write: personal copy created', {
            newId: targetDashboardId,
          });
        }
      }

      const response = await api.put<ApiResponse<Dashboard>>(`dashboards/${targetDashboardId}`, {
        widgets: snapshot.widgets,
        layouts: snapshot.layouts,
        version: targetVersion,
      });

      const updated = response.data;
      // Merge the server-assigned fields into the draft AS IT IS NOW, not the
      // snapshot this save was taken from: the user may have kept editing while
      // the request was in flight, and replacing the draft with the snapshot
      // visibly snapped those edits back (and then saved the stale layout).
      const latestDraft = draftRef.current ?? snapshot;
      const editedDuringSave =
        latestDraft.widgets !== snapshot.widgets || latestDraft.layouts !== snapshot.layouts;
      const nextDraft = {
        ...latestDraft,
        dashboardId: targetDashboardId,
        version: updated.version,
      };
      actions.replaceDraft(nextDraft);
      draftRef.current = nextDraft;
      actions.setSaveStatus(editedDuringSave ? 'saving' : 'saved');
      if (editedDuringSave) rerun = true;

      queryClient.setQueryData(dashboardQueryKeys.active(userId, tenantId), (prev: unknown) => {
        if (!prev) return prev;
        return { ...(prev as object), ...updated };
      });
    } catch (error: unknown) {
      if (ApiError.isApiError(error) && error.status === HTTP_CONFLICT) {
        logger.warn('[Dashboard] Version conflict — refetching active and reapplying');
        await queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
        const fresh = queryClient.getQueryData<ActiveDashboard>(
          dashboardQueryKeys.active(userId, tenantId)
        );
        const latest = draftRef.current ?? currentDraft;
        if (fresh && latest) {
          actions.replaceDraft({
            dashboardId: fresh.dashboardId,
            widgets: latest.widgets.map((w) => ({
              id: w.id,
              type: w.type as WidgetType,
              config: w.config,
            })),
            layouts: latest.layouts,
            version: fresh.version,
          });
          actions.markDirty();
        } else {
          actions.exitEditMode();
        }
      } else {
        logger.error('[Dashboard] Auto-save failed', {
          error: error instanceof Error ? error.message : String(error),
        });
        actions.setSaveStatus('error');
      }
    } finally {
      isSavingRef.current = false;
      if (rerun || saveRequestedRef.current) {
        // Persist the edits that arrived mid-flight, against the new version.
        void performSaveRef.current();
      }
    }
  }, [actions, queryClient, performCow, userId, tenantId]);
  useEffect(() => {
    performSaveRef.current = performSave;
  }, [performSave]);

  useEffect(() => {
    if (!draft || !isDirty || saveStatusRef.current === 'error') return;

    if (debounceTimerRef.current) {
      clearTimeout(debounceTimerRef.current);
    }

    debounceTimerRef.current = setTimeout(() => {
      void performSave();
    }, DEBOUNCE_MS);

    return () => {
      if (debounceTimerRef.current) {
        clearTimeout(debounceTimerRef.current);
        debounceTimerRef.current = null;
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on content (widgets/layouts), not the draft object itself
  }, [draft?.widgets, draft?.layouts, isDirty, performSave]);

  // Reset COW flag when exiting edit mode
  useEffect(() => {
    if (!draft) {
      cowCompletedRef.current = false;
    }
  }, [draft]);

  const retry = useCallback(() => {
    if (saveStatusRef.current === 'error') {
      void performSave();
    }
  }, [performSave]);

  return { retry };
}
