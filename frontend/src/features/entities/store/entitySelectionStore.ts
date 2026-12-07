/**
 * Non-persisted selection state for entity browse cards.
 *
 * Kept separate from asset selection so modifier presses and bulk operations
 * can never cross resource domains. The Set and anchor are id-based, allowing
 * ranges to span virtualized or temporarily unmounted cards.
 */

import { create } from 'zustand';
import { useShallow } from 'zustand/react/shallow';

interface EntitySelectionState {
  selected: Set<string>;
  lastSelectedId: string | null;
  isLocked: boolean;
}

export interface EntitySelectionActions {
  toggle: (id: string) => void;
  add: (ids: readonly string[]) => void;
  remove: (ids: readonly string[]) => void;
  selectRange: (ids: readonly string[]) => void;
  /** Remove ids that no longer belong to the loaded, filtered universe. */
  reconcile: (universeIds: readonly string[]) => void;
  clear: () => void;
  lock: () => void;
  unlock: () => void;
}

const useEntitySelectionStoreInternal = create<
  EntitySelectionState & { actions: EntitySelectionActions }
>()((set) => ({
  selected: new Set<string>(),
  lastSelectedId: null,
  isLocked: false,
  actions: {
    toggle: (id) =>
      set((state) => {
        const selected = new Set(state.selected);
        if (selected.has(id)) selected.delete(id);
        else selected.add(id);
        return { selected, lastSelectedId: id };
      }),
    add: (ids) =>
      set((state) => {
        if (ids.length === 0) return state;
        const selected = new Set(state.selected);
        for (const id of ids) selected.add(id);
        return { selected, lastSelectedId: ids[ids.length - 1] };
      }),
    remove: (ids) =>
      set((state) => {
        if (ids.length === 0) return state;
        const selected = new Set(state.selected);
        for (const id of ids) selected.delete(id);
        return {
          selected,
          lastSelectedId:
            state.lastSelectedId !== null && !selected.has(state.lastSelectedId)
              ? null
              : state.lastSelectedId,
        };
      }),
    selectRange: (ids) =>
      set((state) => {
        if (ids.length === 0) return state;
        const selected = new Set(state.selected);
        for (const id of ids) selected.add(id);
        return { selected, lastSelectedId: ids[ids.length - 1] };
      }),
    reconcile: (universeIds) =>
      set((state) => {
        const universe = new Set(universeIds);
        const selected = new Set([...state.selected].filter((id) => universe.has(id)));
        const lastSelectedId =
          state.lastSelectedId !== null && universe.has(state.lastSelectedId)
            ? state.lastSelectedId
            : null;
        if (
          selected.size === state.selected.size &&
          lastSelectedId === state.lastSelectedId &&
          [...selected].every((id) => state.selected.has(id))
        ) {
          return state;
        }
        return { selected, lastSelectedId };
      }),
    clear: () => set({ selected: new Set<string>(), lastSelectedId: null }),
    lock: () => set({ isLocked: true }),
    unlock: () => set({ isLocked: false }),
  },
}));

export const useIsEntitySelected = (id: string) =>
  useEntitySelectionStoreInternal((state) => state.selected.has(id));

export const useIsEntitySelectionLocked = () =>
  useEntitySelectionStoreInternal((state) => state.isLocked);

export const useSelectedEntityIds = () =>
  useEntitySelectionStoreInternal(useShallow((state) => Array.from(state.selected)));

export const useEntitySelectionCount = () =>
  useEntitySelectionStoreInternal((state) => state.selected.size);

export const useEntitySelectionAnchor = () =>
  useEntitySelectionStoreInternal((state) => state.lastSelectedId);

export const useEntitySelectionActions = () =>
  useEntitySelectionStoreInternal((state) => state.actions);

export const getEntitySelectionSnapshot = (): EntitySelectionState => {
  const { selected, lastSelectedId, isLocked } = useEntitySelectionStoreInternal.getState();
  return { selected, lastSelectedId, isLocked };
};
