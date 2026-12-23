/**
 * useRealtimeChannel — generalized realtime channel subscription.
 *
 * The frontend half of the generalized realtime transport: any feature can
 * subscribe to a typed, tenant-scoped channel (`{domain}:{scope}:{id}`) and
 * receive the frames a domain publishes via the backend's
 * `RealtimePublishRequested` envelope — without owning a socket.
 *
 * Rides the shared WebSocket owned by the app-shell `useWebSocketNotifications`
 * through its decoupled window-event transport:
 * - outbound subscribe/unsubscribe frames via the `realtime-ws-send` event;
 * - inbound frames via the `theme-ws-message` event (the shared message bus);
 * - lifecycle via `realtime-ws-open` / `realtime-ws-close` and the
 *   `window.__realtimeWsConnected` live flag (covers mounting after connect).
 *
 * Never blocks on the socket (same posture as executions): on loss the
 * returned state degrades (`refetching`/`showPausedIndicator`) so callers can
 * fall back to polling; on reconnect it resubscribes and calls `onResubscribe`
 * so callers can resync missed state.
 *
 * Extracted from `useExecutionWebSocket` / `useRunGroupLive`; those predate the
 * generalization and migrate onto this hook as a follow-up.
 */

import { useEffect, useReducer, useRef } from 'react';
import { logger } from '@/utils/logger';
import { initialLiveState, liveReducer, type LiveStatus } from './liveConnectionController';

/** A frame delivered on the shared socket: `{type, ...payload}`. */
export interface RealtimeFrame {
  type?: string;
  /** The channel the server fanned this frame out on. */
  channel?: string;
  [key: string]: unknown;
}

export interface UseRealtimeChannelOptions {
  /** Called for each inbound frame whose `type` is in `messageTypes`. */
  onMessage: (frame: RealtimeFrame) => void;
  /** Frame types this surface cares about (others are ignored). */
  messageTypes: readonly string[];
  /**
   * Called after (re)subscribing on a live socket — the resync point for
   * state that may have changed while disconnected (typically an invalidate).
   */
  onResubscribe?: () => void;
  /**
   * Poll while the socket is not delivering: call `onResubscribe` this often
   * (ms) for as long as `refetching` is true. Without it a surface that only
   * listens shows nothing new where the socket cannot connect at all (a private
   * deployment has no WebSocket endpoint the browser can reach). Leave unset
   * when the caller already polls from the returned `refetching` flag.
   */
  pollWhileDegradedMs?: number;
}

export interface RealtimeChannelState {
  isLive: boolean;
  status: LiveStatus;
  /** UI should poll while true (socket not delivering). */
  refetching: boolean;
  /** Show a "live paused — retrying" affordance. */
  showPausedIndicator: boolean;
}

/**
 * How often a listen-only surface refreshes while the socket is not delivering.
 * Slow enough that a page of open surfaces costs a few requests a minute; fast
 * enough that a change made elsewhere shows up without a reload.
 */
export const DEGRADED_POLL_MS = 15_000;

function sendFrame(action: 'subscribe' | 'unsubscribe', channel: string): void {
  // The WS $default route keys on `type` (see websocket_transport/ws/handlers.py),
  // so the frame MUST use `type: 'subscribe' | 'unsubscribe'`.
  window.dispatchEvent(new CustomEvent('realtime-ws-send', { detail: { type: action, channel } }));
}

/**
 * Mounted hooks per channel, across the whole app.
 *
 * The server keeps ONE subscription per (connection, channel) and
 * `unsubscribe` drops it outright (`ws/subscribe.py: handle_unsubscribe`), so
 * when two surfaces subscribe to the same channel — the dashboard's workflow
 * widget and its expanded copy in the modal, for example — the first one to
 * unmount used to silence the other: it stayed "live" but never saw another
 * frame until the socket reconnected. The unsubscribe frame therefore only
 * goes out when the LAST mounted hook for a channel leaves.
 */
const channelRefCounts = new Map<string, number>();

/**
 * Channels whose last subscriber left (so the server dropped the subscription)
 * and that nobody has re-acquired since. Frames emitted in that gap were never
 * delivered to anyone, so the next subscriber must resync — unlike a first-ever
 * mount (nothing was missed; the consumer's own query fetches) or a mount while
 * another hook kept the channel alive (frames were applied to the cache).
 */
const channelsWithGap = new Set<string>();
/**
 * Last-subscriber releases waiting to become a server-side `unsubscribe`.
 *
 * The server handles every WS frame in its own Lambda invocation, so an
 * `unsubscribe` sent just before a `subscribe` for the same channel can be
 * applied AFTER it — leaving the connection unsubscribed while a hook believes
 * it is live. That is exactly what a route change produces when one surface on
 * a channel replaces another in a single commit (seen live on a test deployment: dashboard
 * → executions hub, no execution frames for the rest of the session). So the
 * unsubscribe waits a short grace period and is cancelled if anyone re-acquires
 * the channel; StrictMode's synchronous remount is covered by the same path.
 * Only when the unsubscribe actually goes out does the channel have a gap.
 */
const UNSUBSCRIBE_GRACE_MS = 1500;
const pendingUnsubscribes = new Map<string, ReturnType<typeof setTimeout>>();

/**
 * Register a mount. Returns whether this subscriber must resync: true when the
 * channel had been released earlier and nobody has listened since.
 */
function acquireChannel(channel: string): { resync: boolean } {
  const next = (channelRefCounts.get(channel) ?? 0) + 1;
  channelRefCounts.set(channel, next);
  // Re-acquired before the release went out: the server never dropped it.
  const pending = pendingUnsubscribes.get(channel);
  if (pending !== undefined) {
    clearTimeout(pending);
    pendingUnsubscribes.delete(channel);
  }
  const resync = next === 1 && channelsWithGap.delete(channel);
  return { resync };
}

/**
 * Register an unmount. When it was the last subscriber, the server-side
 * `unsubscribe` is scheduled (see pendingUnsubscribes) rather than sent.
 */
function releaseChannel(channel: string): void {
  const next = (channelRefCounts.get(channel) ?? 0) - 1;
  if (next > 0) {
    channelRefCounts.set(channel, next);
    return;
  }
  channelRefCounts.delete(channel);
  if (pendingUnsubscribes.has(channel)) return;
  pendingUnsubscribes.set(
    channel,
    setTimeout(() => {
      pendingUnsubscribes.delete(channel);
      if (channelRefCounts.has(channel)) return;
      sendFrame('unsubscribe', channel);
      channelsWithGap.add(channel);
    }, UNSUBSCRIBE_GRACE_MS)
  );
}

/**
 * Subscribe to a realtime channel while mounted. Pass `null` to stay idle
 * (e.g. tenant id not resolved yet).
 */
export function useRealtimeChannel(
  channel: string | null,
  options: UseRealtimeChannelOptions
): RealtimeChannelState {
  const [live, dispatch] = useReducer(liveReducer, initialLiveState);

  // Latest-callback refs so consumers can pass inline handlers without
  // resubscribing the channel on every render. Updated in an effect (never
  // during render — react-hooks/refs) which runs after every render, so the
  // subscription effect below can keep `channel` as its only dependency.
  const onMessageRef = useRef(options.onMessage);
  const onResubscribeRef = useRef(options.onResubscribe);
  const typesRef = useRef<ReadonlySet<string>>(new Set(options.messageTypes));
  useEffect(() => {
    onMessageRef.current = options.onMessage;
    onResubscribeRef.current = options.onResubscribe;
    typesRef.current = new Set(options.messageTypes);
  });

  useEffect(() => {
    if (!channel) return;

    const { resync: missedWhileUnsubscribed } = acquireChannel(channel);
    dispatch({ type: 'connect_start' });
    logger.debug('[useRealtimeChannel] subscribing', { channel });

    const onMessage = (e: Event) => {
      const frame = (e as CustomEvent).detail as RealtimeFrame | undefined;
      if (!frame?.type || !typesRef.current.has(frame.type)) return;
      // Every mounted hook sees every inbound frame; without this a comment on
      // subject A landed in subject B's cache when both panels were mounted.
      // A frame with no channel (older server) is passed through.
      if (frame.channel !== undefined && frame.channel !== channel) return;
      dispatch({ type: 'resynced' });
      onMessageRef.current(frame);
    };

    const goLive = () => {
      dispatch({ type: 'connected' });
      sendFrame('subscribe', channel);
    };

    // A (re)opened socket may have dropped frames while it was down → resync.
    // A mount onto an already-open socket resyncs ONLY if the channel had no
    // listener for a while (see channelsWithGap): a first-ever mount missed
    // nothing — its own query fetches — and resyncing there invalidated every
    // mounted surface's queries on each mount (seen live: the asset list
    // fetched, was cancelled, and fetched again).
    const onOpen = () => {
      goLive();
      onResubscribeRef.current?.();
    };

    const onClose = () => dispatch({ type: 'disconnected' });

    window.addEventListener('theme-ws-message', onMessage);
    window.addEventListener('realtime-ws-open', onOpen);
    window.addEventListener('realtime-ws-close', onClose);

    // The shell socket usually connects BEFORE this hook mounts, so the open
    // event was already missed. Read the live flag the socket owner maintains
    // and go live immediately if connected; otherwise subscribe optimistically
    // (idempotent server-side) and wait for the next open event.
    if ((window as { __realtimeWsConnected?: boolean }).__realtimeWsConnected) {
      goLive();
      if (missedWhileUnsubscribed) onResubscribeRef.current?.();
    } else {
      sendFrame('subscribe', channel);
    }

    return () => {
      // Only the last subscriber releases the server-side subscription (the
      // others still need the frames), and only after a grace period.
      releaseChannel(channel);
      window.removeEventListener('theme-ws-message', onMessage);
      window.removeEventListener('realtime-ws-open', onOpen);
      window.removeEventListener('realtime-ws-close', onClose);
      dispatch({ type: 'disconnected' });
      logger.debug('[useRealtimeChannel] unsubscribed', { channel });
    };
  }, [channel]);

  // The polling fallback. A hidden tab skips its tick and catches up when it is
  // shown again, so a background tab does not keep calling the API.
  const pollMs = options.pollWhileDegradedMs;
  const shouldPoll = Boolean(channel) && live.refetching && Boolean(pollMs && pollMs > 0);
  useEffect(() => {
    if (!shouldPoll || !pollMs) return;
    const tick = () => {
      if (document.visibilityState === 'hidden') return;
      onResubscribeRef.current?.();
    };
    const id = window.setInterval(tick, pollMs);
    document.addEventListener('visibilitychange', tick);
    return () => {
      window.clearInterval(id);
      document.removeEventListener('visibilitychange', tick);
    };
  }, [shouldPoll, pollMs]);

  return {
    isLive: live.status === 'live',
    status: live.status,
    refetching: live.refetching,
    showPausedIndicator: live.showPausedIndicator,
  };
}
