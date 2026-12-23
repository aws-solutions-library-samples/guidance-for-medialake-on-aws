/**
 * Shared realtime transport (frontend half).
 *
 * The app-shell owns a single WebSocket; any feature subscribes to a typed,
 * tenant-scoped channel via {@link useRealtimeChannel} without owning a socket.
 */

export {
  useRealtimeChannel,
  DEGRADED_POLL_MS,
  type RealtimeFrame,
  type RealtimeChannelState,
  type UseRealtimeChannelOptions,
} from './useRealtimeChannel';
export {
  initialLiveState,
  liveReducer,
  type LiveState,
  type LiveStatus,
  type LiveEvent,
} from './liveConnectionController';
