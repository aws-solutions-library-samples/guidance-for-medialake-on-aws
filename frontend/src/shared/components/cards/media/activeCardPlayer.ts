/**
 * Bounded pool deciding which cards may hold a live media player.
 *
 * A card player is a full Omakase player (hls.js + MediaSource + Konva) and it
 * buffers as soon as it mounts, so the count is capped rather than left to however
 * many cards are on screen. Module-level because the budget is per document, and
 * two grids on one screen share it.
 */

import { create } from 'zustand';

/**
 * Ceiling on live players. Twenty matches v1 Media Lake, which loads what is on
 * screen plus a margin. NOT measured against real media — no card player could load
 * in the test environment. Lower it if a full pool is too expensive.
 */
export const MAX_LIVE_CARD_PLAYERS = 20;

interface ActiveCardPlayerActions {
  /** Admit and promote to most-recently-used. `force` (a press) is always admitted. */
  claim: (id: string, force?: boolean) => void;
  /** Remove this card's place. Ignores ids that hold none. */
  release: (id: string) => void;
  /** Mark as playing; a playing card is never evicted. */
  pin: (id: string) => void;
  /** Clear the pin, only if `id` holds it. */
  unpin: (id: string) => void;
}

interface ActiveCardPlayerState {
  /** Permitted card ids, most-recently-used first. The tail is evicted. */
  liveIds: readonly string[];
  /** The card that is playing, if any. */
  pinnedId: string | null;
  actions: ActiveCardPlayerActions;
}

/**
 * Exported so the ceiling and the eviction choice can be tested directly, and so the
 * cap-of-one boundary can be reached — the store cannot produce it, since only one
 * card is ever pinned.
 *
 * @returns the new order, the same array identity when unchanged, or `null` to refuse.
 */
export function admitToPool(
  liveIds: readonly string[],
  pinnedId: string | null,
  id: string,
  force: boolean,
  cap: number = MAX_LIVE_CARD_PLAYERS
): readonly string[] | null {
  if (liveIds[0] === id) return liveIds;
  const withoutId = liveIds.filter((held) => held !== id);
  // Room without evicting anything.
  if (withoutId.length < cap) return [id, ...withoutId];

  // Full: drop from the tail, skipping whatever is playing.
  const kept = [...withoutId];
  let evictable = kept.length - 1;
  while (evictable >= 0 && kept[evictable] === pinnedId) evictable -= 1;
  if (evictable < 0) {
    // Everything is playing. Refusing beats stopping playback to preload.
    return force ? [id, ...kept] : null;
  }
  kept.splice(evictable, 1);
  return [id, ...kept];
}

const useActiveCardPlayerInternal = create<ActiveCardPlayerState>((set) => ({
  liveIds: [],
  pinnedId: null,
  actions: {
    claim: (id, force = false) =>
      set((s) => {
        const next = admitToPool(s.liveIds, s.pinnedId, id, force);
        if (next === null || next === s.liveIds) return s;
        // A pin on an evicted card would make it permanently un-evictable.
        const pinnedId = s.pinnedId && next.includes(s.pinnedId) ? s.pinnedId : null;
        return { liveIds: next, pinnedId };
      }),

    // Guarded so a late unmount cannot evict the card that took its place.
    release: (id) =>
      set((s) => {
        if (!s.liveIds.includes(id)) return s;
        return {
          liveIds: s.liveIds.filter((held) => held !== id),
          pinnedId: s.pinnedId === id ? null : s.pinnedId,
        };
      }),

    // Promotes too, or playback would sit at the eviction end.
    pin: (id) =>
      set((s) => {
        const next = admitToPool(s.liveIds, s.pinnedId, id, true);
        return {
          pinnedId: id,
          liveIds: next === null || next === s.liveIds ? s.liveIds : next,
        };
      }),

    unpin: (id) => set((s) => (s.pinnedId === id ? { pinnedId: null } : s)),
  },
}));

/** Shared because the renderer claims by id and the card shell queries by id. */
export const cardPlayerIds = {
  video: (itemId: string) => `card-video-${itemId}`,
  audio: (itemId: string) => `card-omakase-audio-${itemId}`,
  segment: (itemId: string) => `card-segment-${itemId}`,
} as const;

/** Whether this card is currently permitted to hold a live player. */
export const useHoldsCardPlayerSlot = (id: string) =>
  useActiveCardPlayerInternal((s) => s.liveIds.includes(id));

/**
 * Keyed on the ITEM, not a slot id: an asset card does not know whether it got the
 * video or audio renderer. Uses `pinnedId`, not membership — membership comes from
 * mere visibility, so gating navigation on it would stop every visible card opening.
 */
export const useCardPlayerIsPlayingForItem = (itemId: string) =>
  useActiveCardPlayerInternal((s) => {
    const pinned = s.pinnedId;
    if (!pinned) return false;
    return (
      pinned === cardPlayerIds.video(itemId) ||
      pinned === cardPlayerIds.audio(itemId) ||
      pinned === cardPlayerIds.segment(itemId)
    );
  });

/** The slot actions. Stable reference — defined once in the store. */
export const useActiveCardPlayerActions = () => useActiveCardPlayerInternal((s) => s.actions);

/** Non-reactive snapshot, for assertions and event handlers. */
export const getActiveCardPlayerSnapshot = () => {
  const { liveIds, pinnedId } = useActiveCardPlayerInternal.getState();
  return { liveIds, pinnedId };
};

/**
 * Non-reactive action access, for imperative callers outside React render
 * (event handlers, and the slot tests, which assert pure state transitions).
 */
export const getActiveCardPlayerActions = () => useActiveCardPlayerInternal.getState().actions;

/** Test-only reset, so one test's slot cannot leak into the next. */
export const __resetActiveCardPlayerForTests = () =>
  useActiveCardPlayerInternal.setState({ liveIds: [], pinnedId: null });
