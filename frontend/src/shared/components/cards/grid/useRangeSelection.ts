/**
 * Explicit modifier-aware card selection.
 *
 * Virtual card containers are selection-neutral by default: every press opens.
 * A surface opts into selection by supplying a CardSelectionController. This
 * prevents generic grids (entities, collections, embedded results) from ever
 * writing to the asset selection store by accident.
 */

import { useCallback, useMemo } from 'react';
import type { PressEvent } from 'react-aria';
import {
  getSelectionSnapshot,
  useSelectionActions,
  type SelectionActions,
} from '@/stores/selectionStore';

/** Pure range computation — exported for property tests. */
export function computeRange(
  orderedIds: readonly string[],
  anchorId: string,
  targetId: string
): string[] | null {
  const a = orderedIds.indexOf(anchorId);
  const b = orderedIds.indexOf(targetId);
  if (a === -1 || b === -1) return null;
  const [lo, hi] = a < b ? [a, b] : [b, a];
  return orderedIds.slice(lo, hi + 1);
}

export interface RangeSelectionSnapshot {
  lastSelectedId: string | null;
}

/**
 * A controller consumes modifier presses that change selection. Returning false
 * leaves the press to the card container, which opens the item.
 */
export interface CardSelectionController<T extends { id: string }> {
  handlePress: (item: T, event: PressEvent, orderedIds: readonly string[]) => boolean;
}

/** Shared range semantics used by the asset and entity selection domains. */
export function createRangeSelectionController<T extends { id: string }>(
  actions: Pick<SelectionActions, 'toggle' | 'selectRange'>,
  getSnapshot: () => RangeSelectionSnapshot
): CardSelectionController<T> {
  return {
    handlePress(item, event, orderedIds) {
      if (event.metaKey || event.ctrlKey) {
        actions.toggle(item.id);
        return true;
      }
      if (event.shiftKey) {
        const { lastSelectedId } = getSnapshot();
        const range = lastSelectedId ? computeRange(orderedIds, lastSelectedId, item.id) : null;
        if (range) actions.selectRange(range);
        else actions.toggle(item.id);
        return true;
      }
      return false;
    },
  };
}

/** Asset-domain controller preserving the established cmd/ctrl/shift semantics. */
export function useAssetRangeSelectionController<
  T extends { id: string },
>(): CardSelectionController<T> {
  const actions = useSelectionActions();
  return useMemo(() => createRangeSelectionController<T>(actions, getSelectionSnapshot), [actions]);
}

/**
 * Build the press callback used by virtual and grouped card containers.
 * Without a controller, modifiers are irrelevant and every press opens.
 */
export function useCardPressHandler<T extends { id: string }>(
  orderedIds: readonly string[],
  onOpen?: (item: T) => void,
  selectionController?: CardSelectionController<T>
) {
  return useCallback(
    (item: T, event: PressEvent) => {
      if (selectionController?.handlePress(item, event, orderedIds)) return;
      onOpen?.(item);
    },
    [orderedIds, onOpen, selectionController]
  );
}

/**
 * Compatibility hook for existing direct consumers. New card containers should
 * receive an explicit controller and use useCardPressHandler.
 */
export function useRangeSelection<T extends { id: string }>(
  orderedIds: readonly string[],
  onOpen?: (item: T) => void
) {
  const controller = useAssetRangeSelectionController<T>();
  return useCardPressHandler(orderedIds, onOpen, controller);
}
