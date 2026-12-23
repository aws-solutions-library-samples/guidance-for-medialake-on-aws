/**
 * Widget Filter Persistence Hook
 *
 * Exposes saveWidgetFilter that:
 * (a) On a personal dashboard WITH an active draft: applies the change to the
 *     draft (the auto-save hook will PUT the draft).
 * (b) On a personal dashboard WITHOUT a draft (view mode): optimistically
 *     updates the active-dashboard query cache and debounces a PUT
 *     dashboards/{id} with the full widget list and current version. On 409,
 *     silently refetches the active dashboard and reapplies the filter before
 *     retrying once.
 * (c) On a governance-tier dashboard: stores session-only state (no API call,
 *     never triggers COW).
 *
 * Every widget persists a filter under `config.filters.<filterSchemaFieldKey>` —
 * the same key the filter slot writes and `useWidgetConfig` reads. There is no
 * per-widget key remapping: a widget reading a different key than the one
 * written is a widget whose header filter silently does nothing.
 */

import { useCallback, useRef } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { api, ApiError, type ApiResponse } from '@/shared/api';
import { useAuthUser } from '@/features/auth';
import { logger } from '@/utils/logger';
import { useDashboardActions, useDraft } from '../store/dashboardStore';
import { dashboardQueryKeys } from '../api/keys';
import type { ActiveDashboard, Dashboard } from '../api/types';

const DEBOUNCE_MS = 600;
const HTTP_CONFLICT = 409;

interface FilterableWidget {
  id: string;
  config?: Record<string, unknown>;
}

/**
 * Return a copy of `widgets` with the filter value applied to the target
 * widget under `config.filters.<filterKey>`.
 */
function applyFilterToWidgets<W extends FilterableWidget>(
  widgets: readonly W[],
  widgetId: string,
  filterKey: string,
  value: unknown
): W[] {
  return widgets.map((w) => {
    if (w.id !== widgetId) return w;
    return {
      ...w,
      config: {
        ...(w.config ?? {}),
        filters: {
          ...((w.config?.filters as Record<string, unknown>) ?? {}),
          [filterKey]: value,
        },
      },
    };
  });
}

/**
 * Read the persisted filter values for a widget, keyed by filter-schema field
 * key — exactly how they were written.
 */
export function getPersistedWidgetFilters(widget: FilterableWidget): Record<string, unknown> {
  return { ...((widget.config?.filters as Record<string, unknown>) ?? {}) };
}

interface UseWidgetFilterPersistenceOptions {
  activeDashboard: ActiveDashboard | undefined;
}

export function useWidgetFilterPersistence({ activeDashboard }: UseWidgetFilterPersistenceOptions) {
  const actions = useDashboardActions();
  const draft = useDraft();
  const queryClient = useQueryClient();
  const user = useAuthUser();
  const userId = user?.id ?? '';
  const tenantId = user?.tenantId ?? '';
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const isSavingRef = useRef(false);
  // Holds the most recent filter payload received while a save is already in
  // flight, so the latest selection is persisted once the current PUT settles
  // instead of being silently dropped.
  const pendingRef = useRef<{ widgetId: string; filterKey: string; value: unknown } | null>(null);

  // Declared before its caller; stable across renders (it reads refs and the query client
  // only), and named so it can flush a pending payload by calling itself.
  const performFilterSave = useCallback(
    async function save(
      dashboardId: string,
      version: number,
      widgets: ActiveDashboard['widgets'],
      widgetId: string,
      filterKey: string,
      value: unknown
    ): Promise<void> {
      if (isSavingRef.current) {
        // A save is already in flight — remember the latest payload so it is
        // persisted (with a fresh version) once the current PUT settles.
        pendingRef.current = { widgetId, filterKey, value };
        return;
      }
      isSavingRef.current = true;

      try {
        await api.put<ApiResponse<Dashboard>>(`dashboards/${dashboardId}`, { widgets, version });
        void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
      } catch (error: unknown) {
        if (ApiError.isApiError(error) && error.status === HTTP_CONFLICT) {
          logger.warn('[Dashboard] Filter save version conflict — refetching and reapplying');
          await queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });

          // Re-read the fresh active dashboard and reapply the filter
          const fresh = queryClient.getQueryData<ActiveDashboard>(
            dashboardQueryKeys.active(userId, tenantId)
          );
          if (fresh) {
            const retriedWidgets = applyFilterToWidgets(fresh.widgets, widgetId, filterKey, value);
            try {
              await api.put<ApiResponse<Dashboard>>(`dashboards/${fresh.dashboardId}`, {
                widgets: retriedWidgets,
                version: fresh.version,
              });
              void queryClient.invalidateQueries({ queryKey: dashboardQueryKeys.activePrefix() });
            } catch (retryError: unknown) {
              logger.error('[Dashboard] Filter save retry failed', {
                error: retryError instanceof Error ? retryError.message : String(retryError),
              });
            }
          }
        } else {
          logger.error('[Dashboard] Filter save failed', {
            error: error instanceof Error ? error.message : String(error),
          });
        }
      } finally {
        isSavingRef.current = false;

        // Flush any filter change that arrived while this save was in flight,
        // using the fresh active dashboard from the query cache so the PUT
        // carries the latest version number.
        const pending = pendingRef.current;
        if (pending) {
          pendingRef.current = null;
          const fresh = queryClient.getQueryData<ActiveDashboard>(
            dashboardQueryKeys.active(userId, tenantId)
          );
          if (fresh) {
            const pendingWidgets = applyFilterToWidgets(
              fresh.widgets,
              pending.widgetId,
              pending.filterKey,
              pending.value
            );
            void save(
              fresh.dashboardId,
              fresh.version,
              pendingWidgets,
              pending.widgetId,
              pending.filterKey,
              pending.value
            );
          } else {
            logger.warn(
              '[Dashboard] Dropping pending filter save — active dashboard missing from cache'
            );
          }
        }
      }
    },
    [queryClient, userId, tenantId]
  );

  const saveWidgetFilter = useCallback(
    (widgetId: string, filterKey: string, value: unknown) => {
      if (!activeDashboard) return;

      // Governance-tier dashboards: session-only, no API call, no COW
      if (activeDashboard.source !== 'user') {
        actions.setWidgetFilter(widgetId, filterKey, value);
        return;
      }

      // Personal dashboard with an active draft — update the draft
      if (draft) {
        actions.updateDraftWidgets(applyFilterToWidgets(draft.widgets, widgetId, filterKey, value));
        return;
      }

      // Personal dashboard, view mode (no draft): persist directly via PUT
      const updatedWidgets = applyFilterToWidgets(
        activeDashboard.widgets,
        widgetId,
        filterKey,
        value
      );

      // Optimistically update the query cache
      queryClient.setQueryData<ActiveDashboard>(
        dashboardQueryKeys.active(userId, tenantId),
        (prev) => {
          if (!prev) return prev;
          return { ...prev, widgets: updatedWidgets };
        }
      );

      // Debounce the PUT
      if (debounceRef.current) {
        clearTimeout(debounceRef.current);
      }

      debounceRef.current = setTimeout(() => {
        void performFilterSave(
          activeDashboard.dashboardId,
          activeDashboard.version,
          updatedWidgets,
          widgetId,
          filterKey,
          value
        );
      }, DEBOUNCE_MS);
    },
    [activeDashboard, draft, actions, queryClient, userId, tenantId, performFilterSave]
  );

  return { saveWidgetFilter };
}
