/**
 * Global Asset Selection Store
 *
 * The ONE selection mechanism for asset browsing surfaces (grid, list, table,
 * search). Selection is id-math over asset ids, so it works across unmounted
 * virtualized rows and across route changes.
 *
 * NOT persisted — selection survives SPA navigation until cleared, but not a
 * reload. This is deliberate: a reload is a fresh browsing session.
 *
 * Rules:
 * - Never export the internal store directly
 * - Only export atomic selector hooks + a single actions hook
 */

import { create } from 'zustand';
import { useShallow } from 'zustand/react/shallow';

// Types

interface SelectionState {
  selected: Set<string>;
  /** Anchor for shift-range selection (the last explicitly toggled/added id). */
  lastSelectedId: string | null;
}

export interface SelectionActions {
  /** Toggle one id; sets it as the range anchor. */
  toggle: (id: string) => void;
  /** Add ids (idempotent); anchor moves to the last added id. */
  add: (ids: string[]) => void;
  /** Remove ids; anchor is cleared if it was removed. */
  remove: (ids: string[]) => void;
  /** Additive range select; anchor moves to the last id of the range. */
  selectRange: (ids: string[]) => void;
  clear: () => void;
}

// Internal Store (never exported)

const useSelectionStoreInternal = create<SelectionState & { actions: SelectionActions }>()(
  (set) => ({
    selected: new Set<string>(),
    lastSelectedId: null,

    actions: {
      toggle: (id) =>
        set((s) => {
          const selected = new Set(s.selected);
          if (selected.has(id)) {
            selected.delete(id);
          } else {
            selected.add(id);
          }
          return { selected, lastSelectedId: id };
        }),

      add: (ids) =>
        set((s) => {
          if (ids.length === 0) return s;
          const selected = new Set(s.selected);
          for (const id of ids) selected.add(id);
          return { selected, lastSelectedId: ids[ids.length - 1] };
        }),

      remove: (ids) =>
        set((s) => {
          if (ids.length === 0) return s;
          const selected = new Set(s.selected);
          for (const id of ids) selected.delete(id);
          const lastSelectedId =
            s.lastSelectedId !== null && !selected.has(s.lastSelectedId) ? null : s.lastSelectedId;
          return { selected, lastSelectedId };
        }),

      selectRange: (ids) =>
        set((s) => {
          if (ids.length === 0) return s;
          const selected = new Set(s.selected);
          for (const id of ids) selected.add(id);
          return { selected, lastSelectedId: ids[ids.length - 1] };
        }),

      clear: () => set({ selected: new Set<string>(), lastSelectedId: null }),
    },
  })
);

// PUBLIC API — Atomic Selectors (never export store directly)

/** Per-card membership — re-renders only when THIS id's membership flips. */
export const useIsSelected = (id: string) => useSelectionStoreInternal((s) => s.selected.has(id));

/** Stable-by-content array of selected ids. */
export const useSelectedIds = () =>
  useSelectionStoreInternal(useShallow((s) => Array.from(s.selected)));

export const useSelectionCount = () => useSelectionStoreInternal((s) => s.selected.size);

export const useLastSelectedId = () => useSelectionStoreInternal((s) => s.lastSelectedId);

export const useSelectionActions = () => useSelectionStoreInternal((s) => s.actions);

/** Non-reactive snapshot access for event handlers (range math). */
export const getSelectionSnapshot = () => {
  const { selected, lastSelectedId } = useSelectionStoreInternal.getState();
  return { selected, lastSelectedId };
};
