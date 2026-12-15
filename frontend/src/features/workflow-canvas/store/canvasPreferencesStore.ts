/**
 * Canvas Preferences Store — per-user VIEW preferences for the workflow canvas,
 * persisted to localStorage (same pattern as palettePreferencesStore).
 *
 * `density` is the one lever that makes a 30-node pipeline fit on a screen.
 * It is a canvas-wide view state, deliberately NOT per node: the variable-height
 * parts of a node face (identity subline, preview region, pinned parameter chips)
 * are what make the canvas tall, and the person who wants it compact wants ALL
 * of it compact. Ports are never hidden by density — an edge has to land on a
 * handle, and the port row is what tells you which.
 *
 * `compact` is also what a collapsed block renders in: its members' faces drop
 * to the same compact form, so "collapse this block" and "make the canvas
 * compact" are one visual language rather than two.
 *
 * Rules:
 * - Never export the internal store directly
 * - Only export atomic selector hooks + a single actions hook
 */

import { create } from 'zustand';
import { createJSONStorage, persist } from 'zustand/middleware';

export type CanvasDensity = 'comfortable' | 'compact';

interface CanvasPreferencesState {
  density: CanvasDensity;
  /**
   * Show, beside each field of the reference picker, the value the pipeline's
   * last run produced. Off until asked for: it costs one request per upstream
   * step, and a person who turned it on wants it on next time too.
   */
  showLastRunValues: boolean;
}

interface CanvasPreferencesActions {
  setDensity: (density: CanvasDensity) => void;
  toggleDensity: () => void;
  setShowLastRunValues: (show: boolean) => void;
}

const useCanvasPreferencesInternal = create<
  CanvasPreferencesState & { actions: CanvasPreferencesActions }
>()(
  persist(
    (set) => ({
      density: 'comfortable',
      showLastRunValues: false,
      actions: {
        setShowLastRunValues: (showLastRunValues) => set({ showLastRunValues }),
        setDensity: (density) => set({ density }),
        toggleDensity: () =>
          set((s) => ({ density: s.density === 'comfortable' ? 'compact' : 'comfortable' })),
      },
    }),
    {
      name: 'workflow-canvas-preferences',
      storage: createJSONStorage(() => localStorage),
      partialize: (state) => ({
        density: state.density,
        showLastRunValues: state.showLastRunValues,
      }),
    }
  )
);

// PUBLIC API — atomic selectors only
export const useCanvasDensity = () => useCanvasPreferencesInternal((s) => s.density);
export const useShowLastRunValues = () => useCanvasPreferencesInternal((s) => s.showLastRunValues);
export const useCanvasPreferencesActions = () => useCanvasPreferencesInternal((s) => s.actions);

/** Non-hook read, for tests and imperative callers. */
export const getCanvasDensity = () => useCanvasPreferencesInternal.getState().density;

/**
 * Subscribe to density CHANGES (fires only when the value actually changes).
 * For state that must reset whenever density flips — a block's collapse
 * override — without a render-time effect.
 */
export const subscribeCanvasDensity = (listener: (density: CanvasDensity) => void) =>
  useCanvasPreferencesInternal.subscribe((state, prev) => {
    if (state.density !== prev.density) listener(state.density);
  });
