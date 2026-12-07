/**
 * Tour run state (Zustand) — which tour is running, its resolved steps, and the
 * current step. Transient UI state only: durable progress (completed/dismissed,
 * resume point) is persisted by the runner through me/settings.
 *
 * Project convention: the store is never exported — only selector hooks and one
 * actions hook.
 */

import { create } from 'zustand';
import type { TourRunStatus, TourStep } from './types';

interface ActiveRun {
  tourId: string;
  /** Steps after audience filtering, in order. */
  steps: TourStep[];
  index: number;
  status: TourRunStatus;
}

interface TourState {
  run: ActiveRun | null;
  actions: TourActions;
}

interface TourActions {
  /** Begin (or restart) a tour with already-filtered steps. */
  begin: (tourId: string, steps: TourStep[], index?: number) => void;
  /** Move to a step index (clamped). */
  goTo: (index: number) => void;
  setStatus: (status: TourRunStatus) => void;
  /** Clear the active run. Persistence is the caller's job. */
  clear: () => void;
}

const useTourStoreInternal = create<TourState>()((set) => ({
  run: null,
  actions: {
    begin: (tourId, steps, index = 0) =>
      set({
        run: {
          tourId,
          steps,
          index: Math.min(Math.max(index, 0), Math.max(steps.length - 1, 0)),
          status: 'navigating',
        },
      }),
    goTo: (index) =>
      set((s) =>
        s.run && index >= 0 && index < s.run.steps.length
          ? { run: { ...s.run, index, status: 'navigating' } }
          : s
      ),
    setStatus: (status) => set((s) => (s.run ? { run: { ...s.run, status } } : s)),
    clear: () => set({ run: null }),
  },
}));

export const useActiveTourRun = () => useTourStoreInternal((s) => s.run);
export const useActiveTourId = () => useTourStoreInternal((s) => s.run?.tourId ?? null);
export const useIsTourRunning = () => useTourStoreInternal((s) => s.run !== null);
export const useTourRunActions = () => useTourStoreInternal((s) => s.actions);

/** Non-reactive clear, for teardown outside React (tests, sign-out). */
export const clearActiveTourRun = () => useTourStoreInternal.getState().actions.clear();

/** Non-reactive read for event handlers outside React render. */
export const getActiveTourRun = () => useTourStoreInternal.getState().run;
