import { act, renderHook } from '@testing-library/react';
import type { PressEvent } from 'react-aria';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useCardPressHandler } from '@/shared/components/cards/grid/useRangeSelection';
import {
  getEntitySelectionSnapshot,
  useEntitySelectionActions,
  useEntitySelectionCount,
  useIsEntitySelected,
  useIsEntitySelectionLocked,
  useSelectedEntityIds,
  type EntitySelectionActions,
} from '../entitySelectionStore';
import { useEntityRangeSelectionController } from '../useEntityRangeSelectionController';

let actions: EntitySelectionActions;

beforeEach(() => {
  actions = renderHook(() => useEntitySelectionActions()).result.current;
  act(() => {
    actions.clear();
    actions.unlock();
  });
});

describe('entitySelectionStore', () => {
  it('maintains an independent Set and additive range anchor', () => {
    act(() => actions.toggle('e-1'));
    act(() => actions.selectRange(['e-1', 'e-2', 'e-3']));

    expect([...getEntitySelectionSnapshot().selected]).toEqual(['e-1', 'e-2', 'e-3']);
    expect(getEntitySelectionSnapshot().lastSelectedId).toBe('e-3');
  });

  it('reconciles selection and anchor against the loaded visible universe', () => {
    act(() => actions.add(['e-1', 'e-2', 'e-3']));
    act(() => actions.reconcile(['e-1', 'e-2']));

    expect([...getEntitySelectionSnapshot().selected]).toEqual(['e-1', 'e-2']);
    expect(getEntitySelectionSnapshot().lastSelectedId).toBeNull();
  });

  it('retains rejected ids when completed ids are removed', () => {
    act(() => actions.add(['deleted', 'rejected', 'not-attempted']));
    act(() => actions.remove(['deleted']));

    expect([...getEntitySelectionSnapshot().selected]).toEqual(['rejected', 'not-attempted']);
  });

  it('exposes focused membership, ids, count, and lock selectors', () => {
    const selected = renderHook(() => useIsEntitySelected('e-2'));
    const ids = renderHook(() => useSelectedEntityIds());
    const count = renderHook(() => useEntitySelectionCount());
    const locked = renderHook(() => useIsEntitySelectionLocked());

    act(() => {
      actions.add(['e-1', 'e-2']);
      actions.lock();
    });

    expect(selected.result.current).toBe(true);
    expect(ids.result.current).toEqual(['e-1', 'e-2']);
    expect(count.result.current).toBe(2);
    expect(locked.result.current).toBe(true);
    expect(getEntitySelectionSnapshot().isLocked).toBe(true);

    act(() => actions.unlock());
    expect(locked.result.current).toBe(false);
  });

  it('keeps internal cleanup available while user selection is locked', () => {
    act(() => {
      actions.add(['gone', 'keep']);
      actions.lock();
      actions.remove(['gone']);
      actions.reconcile(['keep']);
    });

    expect([...getEntitySelectionSnapshot().selected]).toEqual(['keep']);
    expect(getEntitySelectionSnapshot().isLocked).toBe(true);

    act(() => actions.clear());
    expect(getEntitySelectionSnapshot()).toEqual({
      selected: new Set(),
      lastSelectedId: null,
      isLocked: true,
    });
  });

  it('clear resets ids and range anchor without changing the lock', () => {
    act(() => actions.add(['e-1', 'e-2']));
    act(() => actions.clear());

    expect(getEntitySelectionSnapshot()).toEqual({
      selected: new Set(),
      lastSelectedId: null,
      isLocked: false,
    });
  });
});

describe('useEntityRangeSelectionController', () => {
  const entities = [{ id: 'e-1' }, { id: 'e-2' }, { id: 'e-3' }];
  const ids = entities.map((entity) => entity.id);

  it('preserves additive ranges while unlocked', () => {
    const onOpen = vi.fn();
    const { result } = renderHook(() => {
      const controller = useEntityRangeSelectionController<(typeof entities)[number]>();
      return useCardPressHandler(ids, onOpen, controller);
    });

    act(() => result.current(entities[0], { metaKey: true } as PressEvent));
    act(() => result.current(entities[2], { shiftKey: true } as PressEvent));

    expect([...getEntitySelectionSnapshot().selected]).toEqual(ids);
    expect(onOpen).not.toHaveBeenCalled();
  });

  it('consumes modifier selection while locked but still allows plain opening', () => {
    const onOpen = vi.fn();
    const { result } = renderHook(() => {
      const controller = useEntityRangeSelectionController<(typeof entities)[number]>();
      return useCardPressHandler(ids, onOpen, controller);
    });
    act(() => actions.lock());

    act(() => result.current(entities[0], { metaKey: true } as PressEvent));
    act(() => result.current(entities[1], { ctrlKey: true } as PressEvent));
    act(() => result.current(entities[2], { shiftKey: true } as PressEvent));

    expect(getEntitySelectionSnapshot().selected.size).toBe(0);
    expect(onOpen).not.toHaveBeenCalled();

    act(() => result.current(entities[1], {} as PressEvent));
    expect(onOpen).toHaveBeenCalledWith(entities[1]);
  });
});
