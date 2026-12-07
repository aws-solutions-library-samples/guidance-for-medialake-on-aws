/**
 * liveConnectionController — pure live-resilience state machine.
 *
 * Live surfaces (list, canvas, asset tab) ride the shared realtime WebSocket but
 * must never *block* on it: on socket loss the UI degrades to periodic refetch
 * and shows a "live paused — retrying" affordance; on reconnect it resyncs from
 * the server's initialState and resumes live updates.
 *
 * This module is the framework-free brain of that behaviour so it is unit-
 * testable without a real socket or React. The hook wires it to timers + the
 * query client.
 */

export type LiveStatus = 'connecting' | 'live' | 'paused' | 'reconnecting';

export interface LiveState {
  status: LiveStatus;
  /** True when the UI should fall back to periodic refetch (socket not live). */
  refetching: boolean;
  /** True when a "live paused — retrying" affordance should show. */
  showPausedIndicator: boolean;
  /** Consecutive failed (re)connect attempts — drives backoff. */
  attempts: number;
}

export type LiveEvent =
  | { type: 'connect_start' }
  | { type: 'connected' }
  | { type: 'disconnected' }
  | { type: 'reconnect_attempt' }
  | { type: 'resynced' };

export const initialLiveState: LiveState = {
  status: 'connecting',
  refetching: true, // refetch until the socket proves live
  showPausedIndicator: false,
  attempts: 0,
};

/** Reduce a live-connection event into the next state (pure). */
export function liveReducer(state: LiveState, event: LiveEvent): LiveState {
  switch (event.type) {
    case 'connect_start':
      return { ...state, status: 'connecting', refetching: true, showPausedIndicator: false };
    case 'connected':
      // Socket live → stop the refetch fallback, clear the paused indicator,
      // reset backoff. A resync (initialState) is expected next.
      return { status: 'live', refetching: false, showPausedIndicator: false, attempts: 0 };
    case 'disconnected':
      // Never block: fall back to periodic refetch + show the paused affordance.
      return { ...state, status: 'paused', refetching: true, showPausedIndicator: true };
    case 'reconnect_attempt':
      return { ...state, status: 'reconnecting', attempts: state.attempts + 1 };
    case 'resynced':
      // A queued/stale frame delivered after the socket dropped must not
      // silently disable the refetch fallback while degraded ('paused' or
      // 'reconnecting') — only a confirmed 'connected' restores live
      // behaviour. While 'connecting' (mount-before-open, optimistic
      // subscribe) a flowing frame is proof of delivery, so clearing is safe.
      if (state.status !== 'connecting' && state.status !== 'live') return state;
      return { ...state, refetching: false, showPausedIndicator: false };
    default:
      return state;
  }
}

/** Exponential backoff (ms) for the Nth reconnect attempt, capped. */
export function reconnectDelayMs(
  attempts: number,
  { baseMs = 1000, capMs = 30_000 }: { baseMs?: number; capMs?: number } = {}
): number {
  const delay = baseMs * 2 ** Math.max(0, attempts - 1);
  return Math.min(delay, capMs);
}
