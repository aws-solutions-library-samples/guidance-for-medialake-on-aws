/**
 * Selection for the collection's item grid.
 *
 * Local to the detail screen on purpose: the global asset selection store belongs to the asset
 * grids, and a collection holds entities and segments too. Cmd/ctrl toggles one item, shift
 * selects the range from the last one touched, both through the shared range controller.
 */

import { useCallback, useMemo, useState } from 'react';
import {
  createRangeSelectionController,
  type CardSelectionController,
} from '@/shared/components/cards/grid';

export interface GridSelection {
  selected: ReadonlySet<string>;
  controller: CardSelectionController<{ id: string }>;
  toggle: (id: string) => void;
  clear: () => void;
  /** Keep only ids that are still shown (the list changed under the selection). */
  retain: (ids: ReadonlySet<string>) => void;
}

export function useGridSelection(): GridSelection {
  const [selected, setSelected] = useState<ReadonlySet<string>>(() => new Set());
  // The anchor for shift-range: the last item touched.
  const [lastId, setLastId] = useState<string | null>(null);

  const toggle = useCallback((id: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
    setLastId(id);
  }, []);

  const selectRange = useCallback((ids: string[]) => {
    setSelected((prev) => new Set([...prev, ...ids]));
  }, []);

  const controller = useMemo(
    () =>
      createRangeSelectionController<{ id: string }>(
        {
          toggle,
          selectRange: (ids: string[]) => {
            selectRange(ids);
            setLastId((previous) => ids[ids.length - 1] ?? previous);
          },
        },
        () => ({ lastSelectedId: lastId })
      ),
    [toggle, selectRange, lastId]
  );

  const clear = useCallback(() => {
    setSelected(new Set());
    setLastId(null);
  }, []);

  const retain = useCallback((ids: ReadonlySet<string>) => {
    setSelected((prev) => {
      const next = new Set([...prev].filter((id) => ids.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, []);

  return { selected, controller, toggle, clear, retain };
}
