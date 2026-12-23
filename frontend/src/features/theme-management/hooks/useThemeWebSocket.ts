/**
 * WebSocket Event Handler for Theme Updates
 *
 * Subscribes to `ThemeUpdated` WebSocket events and:
 * 1. Invalidates admin theme React Query cache
 * 2. Re-fetches admin themes from Config Service API
 * 3. If the user's active theme was affected, runs `validateActiveTheme`
 */

import { useEffect, useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { adminThemeKeys } from '../api';
import { useActiveThemeId, useActiveTier, useThemeActions } from '@/stores/themeStore';
import { logger } from '@/utils/logger';

// Types

/** How often the admin themes are refetched while the socket is not connected. */
export const THEME_FALLBACK_POLL_MS = 2 * 60 * 1000;

/** Payload shape for ThemeUpdated WebSocket events */
export interface ThemeUpdatedEvent {
  readonly type: 'ThemeUpdated';
  readonly payload: {
    /** The admin theme ID that was created/updated/deleted */
    readonly themeId: string;
    /** The action that triggered the event */
    readonly action: 'created' | 'updated' | 'published' | 'unpublished' | 'deleted';
    /** Tenant ID scoping the event */
    readonly tenantId: string;
  };
}

/** Options for the useThemeWebSocket hook */
export interface UseThemeWebSocketOptions {
  /** Whether the WebSocket connection is active */
  enabled?: boolean;
}

// Event type guard

/**
 * Type guard to check if a WebSocket message is a ThemeUpdated event.
 */
export function isThemeUpdatedEvent(message: unknown): message is ThemeUpdatedEvent {
  if (typeof message !== 'object' || message === null) return false;
  const msg = message as Record<string, unknown>;
  return msg.type === 'ThemeUpdated' && typeof msg.payload === 'object' && msg.payload !== null;
}

// Hook

/**
 * Hook that listens for `ThemeUpdated` WebSocket events and reacts by
 * invalidating the admin theme cache and validating the active theme.
 *
 * This hook registers a global `message` event listener on `window` that
 * processes WebSocket messages dispatched as custom events. The existing
 * WebSocket infrastructure in the notifications feature dispatches parsed
 * messages to `window` via `CustomEvent`, allowing decoupled listeners.
 *
 * @example
 * ```tsx
 * function ThemeProvider() {
 *   useThemeWebSocket({ enabled: true });
 *   return <>{children}</>;
 * }
 * ```
 */
export function useThemeWebSocket({ enabled = true }: UseThemeWebSocketOptions = {}) {
  const queryClient = useQueryClient();
  const activeThemeId = useActiveThemeId();
  const activeTier = useActiveTier();
  const actions = useThemeActions();

  /**
   * Handles a ThemeUpdated event by invalidating caches and validating
   * the active theme if it was affected.
   */
  const handleThemeUpdated = useCallback(
    async (event: ThemeUpdatedEvent) => {
      const { themeId, action } = event.payload;

      logger.info('[ThemeWebSocket] Received ThemeUpdated event', {
        themeId,
        action,
      });

      // 1. Invalidate admin theme cache and trigger re-fetch
      await queryClient.invalidateQueries({ queryKey: adminThemeKeys.all });

      logger.debug('[ThemeWebSocket] Invalidated admin theme cache');

      // 2. If the user's active theme was affected, validate it
      //    This handles cases where an admin deletes/unpublishes the user's active theme
      if (activeTier === 'admin' && activeThemeId === themeId) {
        logger.info('[ThemeWebSocket] Active theme affected, validating', {
          activeThemeId,
          action,
        });

        // validateActiveTheme handles fallback when admin theme is deleted/unpublished
        if (action === 'deleted' || action === 'unpublished') {
          actions.validateActiveTheme();
        }
      }
    },
    [queryClient, activeThemeId, activeTier, actions]
  );

  /**
   * Processes raw WebSocket messages dispatched as window events.
   */
  const handleWebSocketMessage = useCallback(
    (event: Event) => {
      const customEvent = event as CustomEvent<unknown>;
      const data = customEvent.detail;

      if (isThemeUpdatedEvent(data)) {
        handleThemeUpdated(data);
      }
    },
    [handleThemeUpdated]
  );

  useEffect(() => {
    if (!enabled) return;

    window.addEventListener('theme-ws-message', handleWebSocketMessage);

    logger.debug('[ThemeWebSocket] Subscribed to ThemeUpdated events');

    return () => {
      window.removeEventListener('theme-ws-message', handleWebSocketMessage);
      logger.debug('[ThemeWebSocket] Unsubscribed from ThemeUpdated events');
    };
  }, [enabled, handleWebSocketMessage]);

  // The polling fallback. Where the socket cannot connect (a private deployment
  // has no WebSocket endpoint the browser can reach) no ThemeUpdated event ever
  // arrives, so the admin themes are refetched now and then instead;
  // useThemeRuntime validates the active theme after each load.
  useEffect(() => {
    if (!enabled) return;
    const id = window.setInterval(() => {
      const connected = (window as { __realtimeWsConnected?: boolean }).__realtimeWsConnected;
      if (connected || document.visibilityState === 'hidden') return;
      void queryClient.invalidateQueries({ queryKey: adminThemeKeys.all });
    }, THEME_FALLBACK_POLL_MS);
    return () => window.clearInterval(id);
  }, [enabled, queryClient]);
}
