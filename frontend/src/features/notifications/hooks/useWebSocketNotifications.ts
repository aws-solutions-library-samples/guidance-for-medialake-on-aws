/**
 * WebSocket Notifications Hook
 *
 * Manages WebSocket connection for real-time notification delivery.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { notificationKeys } from '../api/keys';
import { routeNotification, type ToastPreferences } from '../utils/channelRouter';
import { createNotificationToastPresenter } from '../utils/notificationToasts';
import type { ConnectionState, Notification, WebSocketMessage } from '../types';
import { logger } from '@/utils/logger';

export { NOTIFICATION_NAVIGATE_EVENT } from '../utils/notificationToasts';

/**
 * Minimum time between notification-query refetches during a burst (ms). The
 * first message refetches at once; later ones within the window collapse into
 * one trailing refetch.
 */
export const INVALIDATE_THROTTLE_MS = 1_000;

/**
 * Heartbeat interval in milliseconds (30 seconds).
 *
 * WebSocket Heartbeat Interval
 */
const HEARTBEAT_INTERVAL = 30_000;

/** Maximum time to wait for token acquisition before retrying. */
export const TOKEN_ACQUISITION_TIMEOUT = 10_000;

/** Open duration required before a reconnect sequence is considered stable. */
export const STABLE_CONNECTION_INTERVAL = HEARTBEAT_INTERVAL;

/**
 * Base delay for reconnection backoff (1 second).
 */
const RECONNECT_BASE_DELAY = 1000;

/**
 * Maximum delay for reconnection backoff (30 seconds).
 */
const RECONNECT_MAX_DELAY = 30_000;

/**
 * Maximum number of consecutive reconnection attempts before giving up.
 *
 * Without a cap, a permanently failing handshake (e.g. a 502 from a broken
 * $connect integration) would reconnect forever, hammering the endpoint and
 * flooding logs. After this many attempts the hook stops and reports `error`.
 */
export const RECONNECT_MAX_ATTEMPTS = 8;

/**
 * Jitter ratio applied to each backoff delay (full jitter over the lower half).
 *
 * Spreads many clients' reconnect attempts over a window instead of letting them
 * retry on the same deterministic schedule (thundering-herd avoidance).
 */
export const RECONNECT_JITTER_RATIO = 0.5;

/**
 * Calculates reconnection delay with exponential backoff.
 *
 * Reconnection Backoff
 *
 * Formula: min(baseDelay × 2^attempt, maxDelay)
 *
 * Kept pure and deterministic (jitter is applied separately by
 * {@link applyJitter}) so backoff growth stays easy to reason about and test.
 *
 * @param attempt - Current reconnection attempt number (0-indexed)
 * @returns Delay in milliseconds
 */
export function calculateReconnectDelay(attempt: number): number {
  return Math.min(RECONNECT_BASE_DELAY * Math.pow(2, attempt), RECONNECT_MAX_DELAY);
}

/**
 * Applies jitter to a backoff delay, returning a value in
 * `[delay × (1 - ratio), delay]`. Never exceeds the input delay.
 *
 * @param delay - Base delay in milliseconds
 * @param ratio - Fraction of the delay to jitter over (default {@link RECONNECT_JITTER_RATIO})
 * @returns Jittered delay in milliseconds
 */
export function applyJitter(delay: number, ratio: number = RECONNECT_JITTER_RATIO): number {
  const min = delay * (1 - ratio);
  return Math.round(min + Math.random() * (delay - min));
}

/**
 * Returns the jittered delay (ms) before the next reconnect attempt, or `null`
 * to signal that the cap has been reached and reconnection should stop.
 *
 * @param attempt - Current reconnection attempt number (0-indexed)
 * @returns Delay in milliseconds, or `null` to give up
 */
export function getReconnectDelay(attempt: number): number | null {
  if (attempt >= RECONNECT_MAX_ATTEMPTS) {
    return null;
  }
  return applyJitter(calculateReconnectDelay(attempt));
}

interface UseWebSocketNotificationsOptions {
  /** Whether the user is authenticated */
  isAuthenticated: boolean;
  /** Function to get the current access token */
  getAccessToken: () => Promise<string>;
  /** WebSocket endpoint URL (defaults to VITE_WS_ENDPOINT) */
  wsEndpoint?: string;
  /**
   * Authenticated user id. When present, the socket owner subscribes to the
   * per-user notifications channel (`notifications:user:{id}`) on open so the
   * user receives their notification envelopes over the shared transport.
   */
  userId?: string;
  /** Tenant participating in transport ownership. */
  tenantId?: string;
  /** Logical auth-session generation participating in transport ownership. */
  sessionGeneration?: number;
  /** Optional user toast preferences to gate toast popups. */
  toastPreferences?: ToastPreferences;
}

interface UseWebSocketNotificationsReturn {
  /** Current connection state */
  connectionState: ConnectionState;
  /** Manually disconnect the WebSocket */
  disconnect: () => void;
  /** Manually reconnect the WebSocket */
  reconnect: () => void;
}

interface OwnedTimer<T> {
  generation: number;
  timer: T;
}

interface OwnedTokenTimer extends OwnedTimer<ReturnType<typeof setTimeout>> {
  reject: (reason: Error) => void;
}

interface RealtimeWindow extends Window {
  __realtimeWsConnected?: boolean;
}

/**
 * Hook for managing WebSocket connection for real-time notifications.
 *
 * Features:
 * - Automatic connection when authenticated
 * - Heartbeat mechanism (30-second intervals)
 * - Automatic reconnection with exponential backoff
 * - Routes incoming notifications to appropriate channels
 * - Invalidates React Query cache on new notifications
 *
 * @example
 * ```tsx
 * function NotificationProvider() {
 *   const { isAuthenticated, getAccessToken } = useAuth();
 *   const { connectionState } = useWebSocketNotifications({
 *     isAuthenticated,
 *     getAccessToken,
 *   });
 *
 *   return <div>Connection: {connectionState}</div>;
 * }
 * ```
 */
export function useWebSocketNotifications({
  isAuthenticated,
  getAccessToken,
  wsEndpoint = import.meta.env.VITE_WS_ENDPOINT,
  userId,
  tenantId,
  sessionGeneration = 0,
  toastPreferences,
}: UseWebSocketNotificationsOptions): UseWebSocketNotificationsReturn {
  const queryClient = useQueryClient();

  const wsRef = useRef<WebSocket | null>(null);
  const socketGenerationRef = useRef(0);
  const generationRef = useRef(0);
  const heartbeatRef = useRef<OwnedTimer<ReturnType<typeof setInterval>> | null>(null);
  const stabilityTimeoutRef = useRef<OwnedTimer<ReturnType<typeof setTimeout>> | null>(null);
  const tokenTimeoutRef = useRef<OwnedTokenTimer | null>(null);
  const reconnectAttemptRef = useRef(0);
  const reconnectStoppedRef = useRef(false);
  const reconnectTimeoutRef = useRef<OwnedTimer<ReturnType<typeof setTimeout>> | null>(null);
  const connectRef = useRef<(() => Promise<void>) | null>(null);
  const toastPreferencesRef = useRef(toastPreferences);
  const toastPresenterRef = useRef<ReturnType<typeof createNotificationToastPresenter> | null>(
    null
  );
  const invalidateTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const invalidatePendingRef = useRef(false);

  useEffect(() => {
    toastPreferencesRef.current = toastPreferences;
  }, [toastPreferences]);

  // One toast presenter per mount; disposed on unmount so no refresh outlives it.
  useEffect(() => {
    const presenter = createNotificationToastPresenter();
    toastPresenterRef.current = presenter;
    return () => {
      presenter.dispose();
      if (toastPresenterRef.current === presenter) toastPresenterRef.current = null;
    };
  }, []);

  /**
   * Refetch the notification list, unread count and severity summary, throttled:
   * the first call runs at once, later calls inside INVALIDATE_THROTTLE_MS
   * collapse into one trailing refetch. `cancelRefetch: false` lets an in-flight
   * refetch finish instead of restarting it on every message of a burst.
   */
  const invalidateNotificationQueries = useCallback(() => {
    const run = () => {
      const opts = { cancelRefetch: false };
      void queryClient.invalidateQueries({ queryKey: notificationKeys.lists() }, opts);
      void queryClient.invalidateQueries({ queryKey: notificationKeys.unreadCount() }, opts);
      void queryClient.invalidateQueries({ queryKey: notificationKeys.summary() }, opts);
    };
    if (invalidateTimerRef.current) {
      invalidatePendingRef.current = true;
      return;
    }
    run();
    const tick = () => {
      invalidateTimerRef.current = setTimeout(() => {
        invalidateTimerRef.current = null;
        if (!invalidatePendingRef.current) return;
        invalidatePendingRef.current = false;
        run();
        tick();
      }, INVALIDATE_THROTTLE_MS);
    };
    tick();
  }, [queryClient]);

  useEffect(
    () => () => {
      if (invalidateTimerRef.current) clearTimeout(invalidateTimerRef.current);
      invalidateTimerRef.current = null;
      invalidatePendingRef.current = false;
    },
    []
  );

  const [connectionState, setConnectionState] = useState<ConnectionState>('disconnected');

  const isGenerationActive = useCallback(
    (generation: number) => generationRef.current === generation,
    []
  );

  const isSocketOwner = useCallback(
    (generation: number, socket: WebSocket) =>
      generationRef.current === generation &&
      socketGenerationRef.current === generation &&
      wsRef.current === socket,
    []
  );

  /**
   * Stops the heartbeat interval.
   */
  const clearHeartbeat = useCallback((generation?: number) => {
    const owned = heartbeatRef.current;
    if (!owned || (generation !== undefined && owned.generation !== generation)) return;
    clearInterval(owned.timer);
    heartbeatRef.current = null;
  }, []);

  const clearReconnect = useCallback((generation?: number) => {
    const owned = reconnectTimeoutRef.current;
    if (!owned || (generation !== undefined && owned.generation !== generation)) return;
    clearTimeout(owned.timer);
    reconnectTimeoutRef.current = null;
  }, []);

  const clearStabilityTimeout = useCallback((generation?: number) => {
    const owned = stabilityTimeoutRef.current;
    if (!owned || (generation !== undefined && owned.generation !== generation)) return;
    clearTimeout(owned.timer);
    stabilityTimeoutRef.current = null;
  }, []);

  const clearTokenTimeout = useCallback((generation?: number, cancel = false) => {
    const owned = tokenTimeoutRef.current;
    if (!owned || (generation !== undefined && owned.generation !== generation)) return;
    clearTimeout(owned.timer);
    tokenTimeoutRef.current = null;
    if (cancel) owned.reject(new Error('WebSocket token acquisition superseded'));
  }, []);

  /**
   * Handles incoming WebSocket messages.
   *
   * Notification messages are processed directly. Other message types
   * (e.g., `ThemeUpdated`) are dispatched as CustomEvents on `window`
   * so decoupled feature hooks can subscribe without coupling to this hook.
   */
  const handleMessage = useCallback(
    (message: WebSocketMessage, generation: number, socket: WebSocket) => {
      if (!isSocketOwner(generation, socket)) return;
      if (message.type === 'heartbeat') {
        reconnectAttemptRef.current = 0;
        clearStabilityTimeout(generation);
        return;
      }

      // Handle notification messages. The shared transport delivers the
      // envelope as `{type:"notification", notification:{...}, channels:[...]}`
      //; older direct pushes used `payload` without channels.
      if (message.type === 'notification') {
        const envelope = message as unknown as {
          notification?: Notification;
          payload?: Notification;
          channels?: string[];
        };
        const notification = (envelope.notification ?? envelope.payload) as
          Notification | undefined;
        if (!notification || !isSocketOwner(generation, socket)) {
          return;
        }
        // Prefer the SERVER-selected channels (the backend router already gated
        // toast/center on the user's preferences authoritatively). Only recompute
        // client-side for legacy payload messages that carry no channels.
        const channels = Array.isArray(envelope.channels)
          ? envelope.channels
          : routeNotification(notification, toastPreferencesRef.current);

        // Show toast if routed to toast channel. The presenter folds bursts into
        // one summary toast; every notification still reaches the center below.
        if (channels.includes('toast') && isSocketOwner(generation, socket)) {
          toastPresenterRef.current?.present(notification);
        }

        // Invalidate queries if routed to notification center
        if (channels.includes('notification_center')) {
          if (!isSocketOwner(generation, socket)) return;
          invalidateNotificationQueries();
        }

        // Fan job lifecycle notifications out as a decoupled CustomEvent so the
        // chat panel can surface a completion message for a workflow the user
        // launched through the interface agent (agent-launch golden path). The
        // bell/toast above already covers the general notification surface.
        if (
          (notification.type === 'job_completed' || notification.type === 'job_failed') &&
          isSocketOwner(generation, socket)
        ) {
          window.dispatchEvent(new CustomEvent('workflow-notification', { detail: notification }));
        }

        return;
      }

      // Dispatch non-notification messages as CustomEvents for decoupled listeners
      // e.g., ThemeUpdated events consumed by useThemeWebSocket
      if (isSocketOwner(generation, socket)) {
        window.dispatchEvent(new CustomEvent('theme-ws-message', { detail: message }));
      }
    },
    [clearStabilityTimeout, invalidateNotificationQueries, isSocketOwner]
  );

  /**
   * Starts the heartbeat interval.
   */
  const startHeartbeat = useCallback(
    (generation: number, socket: WebSocket) => {
      if (!isSocketOwner(generation, socket)) return;
      clearHeartbeat();
      const timer = setInterval(() => {
        if (isSocketOwner(generation, socket) && socket.readyState === WebSocket.OPEN) {
          socket.send(JSON.stringify({ type: 'heartbeat' }));
        }
      }, HEARTBEAT_INTERVAL);
      heartbeatRef.current = { generation, timer };
    },
    [clearHeartbeat, isSocketOwner]
  );

  /**
   * Schedules a reconnection attempt with exponential backoff.
   */
  const scheduleReconnect = useCallback(
    (generation: number) => {
      // Never queue more than one reconnect at a time. A failed handshake fires
      // both `onerror` and `onclose` (and the connect `catch`); this guard keeps
      // them from stacking multiple pending reconnects.
      if (!isGenerationActive(generation) || reconnectTimeoutRef.current) {
        return;
      }

      const delay = getReconnectDelay(reconnectAttemptRef.current);

      // Cap reached → stop reconnecting so a permanent failure (e.g. a 502
      // handshake) can't loop forever.
      if (delay === null) {
        if (!isGenerationActive(generation)) return;
        logger.warn('[WebSocket] Max reconnect attempts reached; giving up', {
          attempts: reconnectAttemptRef.current,
        });
        reconnectStoppedRef.current = true;
        setConnectionState('error');
        return;
      }

      if (!isGenerationActive(generation) || reconnectStoppedRef.current) return;
      setConnectionState('reconnecting');
      reconnectAttemptRef.current += 1;

      const timer = setTimeout(() => {
        if (!isGenerationActive(generation)) return;
        reconnectTimeoutRef.current = null;
        void connectRef.current?.();
      }, delay);
      reconnectTimeoutRef.current = { generation, timer };
    },
    [isGenerationActive]
  );

  /**
   * Connects to the WebSocket server.
   */
  const connect = useCallback(async () => {
    if (!isAuthenticated || !wsEndpoint || reconnectStoppedRef.current) {
      return;
    }

    const generation = generationRef.current + 1;
    generationRef.current = generation;
    clearReconnect();
    clearHeartbeat();
    clearStabilityTimeout();
    clearTokenTimeout(undefined, true);
    setConnectionState('connecting');

    try {
      const token = await new Promise<string>((resolve, reject) => {
        const timer = setTimeout(
          () => reject(new Error('WebSocket token acquisition timed out')),
          TOKEN_ACQUISITION_TIMEOUT
        );
        tokenTimeoutRef.current = { generation, timer, reject };
        void getAccessToken()
          .then(resolve, reject)
          .finally(() => clearTokenTimeout(generation));
      });
      if (!isGenerationActive(generation) || reconnectStoppedRef.current) return;

      const wsUrl = new URL(wsEndpoint);
      wsUrl.searchParams.set('token', token);
      const socket = new WebSocket(wsUrl.toString());
      if (!isGenerationActive(generation)) {
        socket.close(1000, 'Stale connection owner');
        return;
      }

      wsRef.current = socket;
      socketGenerationRef.current = generation;

      socket.onopen = () => {
        if (!isSocketOwner(generation, socket)) return;
        // Was this a RE-connect (socket dropped and came back), as opposed to
        // the very first connect after mount? Capture before we reset the ref.
        const wasReconnect = reconnectAttemptRef.current > 0;
        setConnectionState('connected');
        startHeartbeat(generation, socket);
        clearStabilityTimeout();
        const stableTimer = setTimeout(() => {
          if (!isSocketOwner(generation, socket)) return;
          reconnectAttemptRef.current = 0;
          stabilityTimeoutRef.current = null;
        }, STABLE_CONNECTION_INTERVAL);
        stabilityTimeoutRef.current = { generation, timer: stableTimer };
        // Subscribe to the per-user notifications channel so this user receives
        // their notification envelopes over the shared transport.
        if (userId && isSocketOwner(generation, socket)) {
          socket.send(
            JSON.stringify({ type: 'subscribe', channel: `notifications:user:${userId}` })
          );
        }
        // Offline-pickup summary: while the socket was down the user may have
        // missed live pushes, but the router still PERSISTED those notifications
        // to the center. On reconnect, refetch the authoritative unread summary
        // (list + count) via REST so the bell/center immediately reflect what
        // accumulated while offline — rather than waiting for the ~60s polling
        // fallback. (Decision: $connect unread summary via authoritative REST
        // refetch, not a replay push.) Skipped on first connect because the
        // initial query already loaded the current state.
        if (wasReconnect) {
          if (!isSocketOwner(generation, socket)) return;
          void queryClient.invalidateQueries({ queryKey: notificationKeys.lists() });
          if (!isSocketOwner(generation, socket)) return;
          void queryClient.invalidateQueries({ queryKey: notificationKeys.unreadCount() });
          if (!isSocketOwner(generation, socket)) return;
          void queryClient.invalidateQueries({ queryKey: notificationKeys.summary() });
        }
        // Expose current status + broadcast open so decoupled feature hooks
        // (e.g. useRealtimeChannel) can (re)send subscriptions on connect —
        // and so a hook that mounts AFTER connect can read the live flag and
        // subscribe immediately instead of waiting for the next open event.
        if (!isSocketOwner(generation, socket)) return;
        (window as RealtimeWindow).__realtimeWsConnected = true;
        window.dispatchEvent(new CustomEvent('realtime-ws-open'));
      };

      socket.onmessage = (event) => {
        if (!isSocketOwner(generation, socket)) return;
        try {
          const message = JSON.parse(event.data) as WebSocketMessage;
          handleMessage(message, generation, socket);
        } catch (error) {
          if (isSocketOwner(generation, socket)) {
            logger.error('[WebSocket] Failed to parse message', { error });
          }
        }
      };

      socket.onclose = (event) => {
        if (!isSocketOwner(generation, socket)) return;
        clearHeartbeat(generation);
        clearStabilityTimeout(generation);
        wsRef.current = null;
        socketGenerationRef.current = 0;
        // Clear the live flag + broadcast close so feature hooks degrade.
        (window as RealtimeWindow).__realtimeWsConnected = false;
        window.dispatchEvent(new CustomEvent('realtime-ws-close'));

        // A synchronous close listener may establish a new owner or disconnect.
        if (!isGenerationActive(generation)) return;
        if (!event.wasClean) {
          // Unexpected close - attempt reconnection
          scheduleReconnect(generation);
        } else {
          setConnectionState('disconnected');
        }
      };

      socket.onerror = () => {
        if (isSocketOwner(generation, socket)) setConnectionState('error');
      };
    } catch (error) {
      if (!isGenerationActive(generation)) return;
      logger.error('[WebSocket] Connection error', { error });
      setConnectionState('error');
      scheduleReconnect(generation);
    }
  }, [
    isAuthenticated,
    wsEndpoint,
    getAccessToken,
    userId,
    clearHeartbeat,
    clearReconnect,
    clearStabilityTimeout,
    clearTokenTimeout,
    isGenerationActive,
    isSocketOwner,
    handleMessage,
    queryClient,
    scheduleReconnect,
    startHeartbeat,
  ]);

  // Reconnect timers call only a connect function from the latest committed render.
  useEffect(() => {
    connectRef.current = connect;
  }, [connect]);

  const releaseConnection = useCallback(
    (reportDisconnected: boolean, reason: string) => {
      const socket = wsRef.current;

      // Invalidate ownership before close can synchronously invoke handlers.
      generationRef.current += 1;
      clearReconnect();
      clearHeartbeat();
      clearStabilityTimeout();
      clearTokenTimeout(undefined, true);
      wsRef.current = null;
      socketGenerationRef.current = 0;
      reconnectAttemptRef.current = 0;
      reconnectStoppedRef.current = false;

      if (socket) {
        const wasConnected = (window as RealtimeWindow).__realtimeWsConnected === true;
        (window as RealtimeWindow).__realtimeWsConnected = false;
        if (wasConnected) window.dispatchEvent(new CustomEvent('realtime-ws-close'));
        socket.close(1000, reason);
      }

      if (reportDisconnected) setConnectionState('disconnected');
    },
    [clearHeartbeat, clearReconnect, clearStabilityTimeout, clearTokenTimeout]
  );

  /**
   * Disconnects from the WebSocket server.
   */
  const disconnect = useCallback(() => {
    releaseConnection(true, 'User initiated disconnect');
  }, [releaseConnection]);

  /**
   * Manually triggers a reconnection.
   */
  const reconnect = useCallback(() => {
    disconnect();
    void connect();
  }, [disconnect, connect]);

  // Outbound send-bridge: decoupled feature hooks dispatch a `realtime-ws-send`
  // window event carrying a frame (e.g. a channel subscribe) and this owner of
  // the socket forwards it. Keeps feature code from holding the WebSocket ref.
  useEffect(() => {
    const onSend = (event: Event) => {
      const frame = (event as CustomEvent).detail;
      const socket = wsRef.current;
      const generation = socketGenerationRef.current;
      if (
        frame &&
        socket &&
        socket.readyState === WebSocket.OPEN &&
        isSocketOwner(generation, socket)
      ) {
        try {
          socket.send(JSON.stringify(frame));
        } catch (error) {
          if (isSocketOwner(generation, socket)) {
            logger.error('[WebSocket] realtime-ws-send failed', { error });
          }
        }
      }
    };
    window.addEventListener('realtime-ws-send', onSend);
    return () => window.removeEventListener('realtime-ws-send', onSend);
  }, [isSocketOwner]);

  // Connect when authenticated; cleanup tears down without updating an unmounted owner.
  useEffect(() => {
    if (isAuthenticated && wsEndpoint) {
      void connect();
    }

    return () => {
      releaseConnection(false, 'Connection owner cleanup');
    };
  }, [isAuthenticated, wsEndpoint, tenantId, sessionGeneration, connect, releaseConnection]);

  return {
    // Without a session or an endpoint there is no connection to describe.
    connectionState: isAuthenticated && wsEndpoint ? connectionState : 'disconnected',
    disconnect,
    reconnect,
  };
}
