/**
 * detailPlayerTimeStore — the asset-detail page's shared player time channel.
 *
 * One singleton time store (see `@/shared/player` playerTimeStore) shared
 * between the detail player (which writes into it via `useOmakasePlayer`'s
 * `timeStore` option) and the components that follow playback — the
 * transcript reader, player lanes, and custom control surfaces.
 *
 * Only one detail player is mounted at a time (PlayerContainer picks a single
 * player per asset), so a singleton is safe here. Card/stamp previews do NOT
 * use this store — each owns a private per-instance store.
 *
 * Following the store conventions, the raw store object is not the primary
 * API: components subscribe through the atomic selector hooks below, and
 * imperative readers use {@link getDetailPlayerTime}.
 */

import {
  createPlayerTimeStore,
  usePlayerCurrentTime,
  usePlayerDuration,
  type PlayerTimeStore,
} from '@/shared/player';

/** The singleton store — pass to `useOmakasePlayer({ timeStore })`. */
export const detailPlayerTimeStore: PlayerTimeStore = createPlayerTimeStore();

/** Subscribe to the detail player's ticking position (leaf components only). */
export function useDetailPlayerCurrentTime(): number {
  return usePlayerCurrentTime(detailPlayerTimeStore);
}

/** Subscribe to the detail player's media duration. */
export function useDetailPlayerDuration(): number {
  return usePlayerDuration(detailPlayerTimeStore);
}

/** Read the current position/duration without subscribing (no re-render). */
export function getDetailPlayerTime(): { currentTime: number; duration: number } {
  const { currentTime, duration } = detailPlayerTimeStore.getState();
  return { currentTime, duration };
}
