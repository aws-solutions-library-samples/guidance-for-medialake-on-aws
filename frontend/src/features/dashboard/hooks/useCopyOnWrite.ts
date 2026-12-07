/**
 * Copy-on-Write Hook
 *
 * When in edit mode on a governance-tier dashboard (source !== 'user'),
 * the FIRST actual change triggers a POST to create a personal copy,
 * then applies the edit to the new copy.
 */

import { useCallback, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { api, ApiError, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import { useDashboardActions } from '../store/dashboardStore';
import { dashboardQueryKeys } from '../api/keys';
import type { ActiveDashboard, Dashboard } from '../api/types';
import type { EditDraft } from '../store/dashboardStore';
import type { WidgetType } from '../types';

interface UseCopyOnWriteOptions {
  activeDashboard: ActiveDashboard | undefined;
  onCopyCreated?: (newDashboard: Dashboard) => void;
  onToast?: (key: string) => void;
}

export function useCopyOnWrite({ activeDashboard, onCopyCreated, onToast }: UseCopyOnWriteOptions) {
  const actions = useDashboardActions();
  const queryClient = useQueryClient();
  const isCreatingRef = useRef(false);

  const needsCow = activeDashboard && activeDashboard.source !== 'user';

  const performCow = useCallback(
    async (applyEdit: (draft: EditDraft) => EditDraft): Promise<boolean> => {
      if (!activeDashboard || !needsCow) return false;
      if (isCreatingRef.current) return false;

      isCreatingRef.current = true;

      try {
        const response = await api.post<ApiResponse<Dashboard>>('dashboards', {
          name: 'My Dashboard',
          copyFrom: activeDashboard.source,
          setDefault: true,
        });

        const newDashboard = response.data;

        const newDraft: EditDraft = {
          dashboardId: newDashboard.dashboardId,
          widgets: newDashboard.widgets.map((w) => ({
            id: w.id,
            type: w.type as WidgetType,
            config: w.config,
          })),
          layouts: newDashboard.layouts,
          version: newDashboard.version,
        };

        const editedDraft = applyEdit(newDraft);
        actions.replaceDraft(editedDraft);

        void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
        void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.lists() });

        onCopyCreated?.(newDashboard);
        onToast?.('MANAGEMENT.COPY_CREATED');

        logger.info('[Dashboard] Copy-on-write: personal copy created', {
          newId: newDashboard.dashboardId,
        });

        return true;
      } catch (error: unknown) {
        if (ApiError.isApiError(error) && error.status === 409) {
          logger.warn('[Dashboard] COW conflict — refetching active');
          void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
        } else {
          logger.error('[Dashboard] COW failed', {
            error: error instanceof Error ? error.message : String(error),
          });
        }
        return false;
      } finally {
        isCreatingRef.current = false;
      }
    },
    [activeDashboard, needsCow, actions, queryClient, onCopyCreated, onToast]
  );

  return { needsCow: !!needsCow, performCow };
}
