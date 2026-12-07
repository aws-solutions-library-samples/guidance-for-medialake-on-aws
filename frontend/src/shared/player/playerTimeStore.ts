/**
 * playerTimeStore — per-player vanilla Zustand store for high-frequency
 * playback time values.
 *
 * `currentTime` updates ~4x/second during playback. Keeping it in React state
 * re-renders every player-state consumer on each tick; keeping it here means:
 *
 * - **Display components** (seek bars, time readouts, waveforms) subscribe
 *   selectively via {@link usePlayerCurrentTime} / {@link usePlayerDuration} —
 *   re-renders are confined to the leaf that shows the value.
 * - **Imperative consumers** (keyboard shortcuts, markers, resume-position
 *   logic) read `store.getState().currentTime` without subscribing — no
 *   re-render at all.
 *
 * Each `useOmakasePlayer` instance owns one store (several players can be
 * mounted at once: detail player + card previews), created with
 * {@link createPlayerTimeStore} and handed to consumers as a stable reference.
 */

import { createStore, type StoreApi } from 'zustand/vanilla';
import { useStore } from 'zustand';

export interface PlayerTimeState {
  /** Current playback position in seconds. */
  currentTime: number;
  /** Total duration in seconds (0 until media loads). */
  duration: number;
  setCurrentTime: (currentTime: number) => void;
  setDuration: (duration: number) => void;
  reset: () => void;
}

export type PlayerTimeStore = StoreApi<PlayerTimeState>;

/** Create a fresh time store for one player instance. */
export function createPlayerTimeStore(): PlayerTimeStore {
  return createStore<PlayerTimeState>((set) => ({
    currentTime: 0,
    duration: 0,
    setCurrentTime: (currentTime) => set({ currentTime }),
    setDuration: (duration) => set({ duration }),
    reset: () => set({ currentTime: 0, duration: 0 }),
  }));
}

/** Subscribe to the ticking playback position (re-renders per tick — use in leaf display components only). */
export function usePlayerCurrentTime(store: PlayerTimeStore): number {
  return useStore(store, (s) => s.currentTime);
}

/** Subscribe to the media duration (updates once per load). */
export function usePlayerDuration(store: PlayerTimeStore): number {
  return useStore(store, (s) => s.duration);
}
