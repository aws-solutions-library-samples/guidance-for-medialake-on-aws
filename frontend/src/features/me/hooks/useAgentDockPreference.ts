/**
 * The "show the Ask the assistant box" preference (`appearance.showAgentDock`).
 *
 * Saved with the user's settings, so it follows them across devices. Absent means on: the
 * box is how most people find the assistant, and only a user who chose to hide it should not
 * see it.
 *
 * The "you hid the box, here is how to get it back" notice is shown once per user. That fact
 * is kept in the onboarding `offered` map (server-side, per user, like the once-only tour
 * offers) under {@link AGENT_DOCK_HIDDEN_NOTICE}, and is written in the SAME save as the
 * preference: the settings PATCH is a read-modify-write of one item, so two saves in flight
 * together could lose one of them.
 */
import { useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { meKeys } from '@/shared/api/queryKeys';
import { logger } from '@/utils/logger';
import { useAuthUser } from '@/features/auth/store/authStore';
import { useSettings, useUpdateSettings } from '../api/meHooks';
import type { MeSettings } from '../types/me.types';

/** Key in `onboarding.offered` recording that the hide notice has been shown. */
export const AGENT_DOCK_HIDDEN_NOTICE = 'agent-dock-hidden-notice';

export interface SetAgentDockOptions {
  /** Record, in the same save, that the hide notice has now been shown. */
  markNoticeSeen?: boolean;
}

/** The user's "show the assistant box" preference, and a setter that applies at once. */
export function useAgentDockPreference(): {
  enabled: boolean | undefined;
  /** What the user sees: absent means on. */
  shown: boolean;
  /** Whether the "how to bring it back" notice has already been shown to this user. */
  noticeSeen: boolean;
  setEnabled: (enabled: boolean, options?: SetAgentDockOptions) => void;
} {
  const user = useAuthUser();
  const signedIn = Boolean(user?.id && user?.tenantId?.trim());
  const { data } = useSettings({ enabled: signedIn });
  const { mutate } = useUpdateSettings();
  const queryClient = useQueryClient();

  const setEnabled = useCallback(
    (enabled: boolean, { markNoticeSeen = false }: SetAgentDockOptions = {}) => {
      // Applied to the cache first, so the dock goes the moment the user asks; the save
      // replaces it with the server's copy, and a failed save puts the old value back.
      const key = meKeys.detail('settings');
      const previous = queryClient.getQueryData<MeSettings>(key);
      if (previous) {
        queryClient.setQueryData<MeSettings>(key, {
          ...previous,
          appearance: { ...previous.appearance, showAgentDock: enabled },
          ...(markNoticeSeen && {
            onboarding: {
              ...previous.onboarding,
              offered: { ...previous.onboarding?.offered, [AGENT_DOCK_HIDDEN_NOTICE]: true },
            },
          }),
        });
      }
      mutate(
        {
          appearance: { showAgentDock: enabled },
          ...(markNoticeSeen && { onboarding: { offered: { [AGENT_DOCK_HIDDEN_NOTICE]: true } } }),
        },
        {
          onError: (error) => {
            if (previous) queryClient.setQueryData(key, previous);
            logger.warn('[Chat] Saving the assistant box preference failed', {
              error: error.message,
            });
          },
        }
      );
    },
    [mutate, queryClient]
  );

  const enabled = data?.appearance?.showAgentDock;
  return {
    enabled,
    shown: enabled !== false,
    noticeSeen: Boolean(data?.onboarding?.offered?.[AGENT_DOCK_HIDDEN_NOTICE]),
    setEnabled,
  };
}
