/**
 * Palette Preferences Store
 *
 * Per-user palette display preferences, persisted to localStorage under
 * 'workflow-palette-preferences' (same pattern as cardPreferencesStore).
 *
 * Rules:
 * - Never export the internal store directly
 * - Only export atomic selector hooks + a single actions hook
 */

import { create } from 'zustand';
import { createJSONStorage, persist } from 'zustand/middleware';

export type PaletteDensity = 'list' | 'grid';

interface PalettePreferencesState {
  /** list = single-column comfortable rows; grid = two-column compact tiles. */
  density: PaletteDensity;
}

interface PalettePreferencesActions {
  setDensity: (density: PaletteDensity) => void;
  toggleDensity: () => void;
}

const usePalettePreferencesInternal = create<
  PalettePreferencesState & { actions: PalettePreferencesActions }
>()(
  persist(
    (set) => ({
      density: 'list',
      actions: {
        setDensity: (density) => set({ density }),
        toggleDensity: () => set((s) => ({ density: s.density === 'list' ? 'grid' : 'list' })),
      },
    }),
    {
      name: 'workflow-palette-preferences',
      storage: createJSONStorage(() => localStorage),
      partialize: (state) => ({ density: state.density }),
    }
  )
);

// PUBLIC API — atomic selectors only
export const usePaletteDensity = () => usePalettePreferencesInternal((s) => s.density);
export const usePalettePreferencesActions = () => usePalettePreferencesInternal((s) => s.actions);
