/**
 * Theme runtime bootstrap — wires the theme store's integration points
 * into the authenticated app shell:
 *
 * 1. Pulls user theme preferences from the backend once per session
 *    (`loadFromBackend`, timestamp-guarded: local wins when newer).
 * 2. Loads the org theme policy and published admin themes into the store
 *    for ALL users (the gallery filter and hidden-theme enforcement are
 *    inert without them).
 * 3. Runs `validateActiveTheme()` after each load so a deleted/unpublished/
 *    policy-hidden active theme falls back gracefully with a toast.
 * 4. Subscribes to `ThemeUpdated` WebSocket events (admin theme changes).
 *
 * Step 2 uses the single self-scoped `config/theme-runtime` endpoint rather
 * than the admin surface (`config/theme-policy` + `config/themes`), which is
 * capability-gated to theme administrators. That keeps ordinary users off the
 * admin endpoints entirely, returns only published themes, and costs one
 * request instead of two.
 *
 * Backend theme endpoints may not exist in every environment yet — the fetch
 * degrades gracefully (logged, store left unchanged).
 */

import { useEffect, useRef } from 'react';
import { api, isApiClientInitialized, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import { useThemeActions } from '@/stores/themeStore';
import type { AdminTheme, OrgThemePolicy } from '@/config/theme-types';
import { useThemeWebSocket } from './useThemeWebSocket';

/** Payload of `GET config/theme-runtime` — resolved context for the caller. */
interface ThemeRuntimeResponse {
  policy: OrgThemePolicy;
  themes: AdminTheme[];
}

export function useThemeRuntime(): void {
  const actions = useThemeActions();
  const bootstrapped = useRef(false);

  // React to admin theme create/update/publish/delete events.
  useThemeWebSocket({ enabled: true });

  useEffect(() => {
    if (bootstrapped.current) return;
    bootstrapped.current = true;

    if (!isApiClientInitialized()) {
      logger.debug('[ThemeRuntime] API client not initialized, skipping bootstrap');
      return;
    }

    void (async () => {
      // 1. Cross-device preferences (local wins when newer).
      await actions.loadFromBackend();

      // 2. Org policy + published admin themes, in one self-scoped read.
      const runtime = await api
        // A user without the grant gets 403 and keeps the built-in themes: expected, not logged.
        .get<ApiResponse<ThemeRuntimeResponse>>('config/theme-runtime', {
          expectedStatuses: [403],
        })
        .then((r) => r.data)
        .catch((error: unknown) => {
          logger.debug('[ThemeRuntime] Theme runtime unavailable', {
            error: error instanceof Error ? error.message : String(error),
          });
          return null;
        });

      // A successful response is authoritative — including an empty list
      // (stale store entries could otherwise block validateActiveTheme's
      // fallback after a theme is unpublished or the org changes).
      if (runtime) {
        actions.setAdminThemes(runtime.themes ?? []);
        if (runtime.policy) actions.setOrgThemePolicy(runtime.policy);
      }

      // 3. Enforce policy / existence against the (possibly stale) active
      //    selection now that the store has real data.
      actions.validateActiveTheme();
    })();
  }, [actions]);
}
