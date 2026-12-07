import { useMemo } from 'react';
import {
  createRangeSelectionController,
  type CardSelectionController,
} from '@/shared/components/cards/grid/useRangeSelection';
import {
  getEntitySelectionSnapshot,
  useEntitySelectionActions,
  useIsEntitySelectionLocked,
} from './entitySelectionStore';

/** Entity-domain range controller with the same additive modifier semantics as assets. */
export function useEntityRangeSelectionController<
  T extends { id: string },
>(): CardSelectionController<T> {
  const actions = useEntitySelectionActions();
  const isLocked = useIsEntitySelectionLocked();
  return useMemo(() => {
    const base = createRangeSelectionController<T>(actions, getEntitySelectionSnapshot);
    return {
      handlePress(item, event, orderedIds) {
        if (isLocked && (event.metaKey || event.ctrlKey || event.shiftKey)) return true;
        return base.handlePress(item, event, orderedIds);
      },
    };
  }, [actions, isLocked]);
}
