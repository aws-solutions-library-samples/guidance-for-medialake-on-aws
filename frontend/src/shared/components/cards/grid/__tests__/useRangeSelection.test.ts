/**
 * useRangeSelection — modifier semantics against the real selectionStore.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import type { PressEvent } from 'react-aria';
import {
  useAssetRangeSelectionController,
  useCardPressHandler,
  useRangeSelection,
} from '../useRangeSelection';
import {
  useSelectionActions,
  getSelectionSnapshot,
  type SelectionActions,
} from '@/stores/selectionStore';

const IDS = ['a', 'b', 'c', 'd', 'e'];
const items = IDS.map((id) => ({ id }));

function press(): PressEvent {
  return {
    type: 'press',
    pointerType: 'mouse',
    target: document.createElement('div'),
    shiftKey: false,
    metaKey: false,
    ctrlKey: false,
    altKey: false,
    x: 0,
    y: 0,
    continuePropagation: () => {},
  } as unknown as PressEvent;
}

function pressWith(overrides: Partial<PressEvent>): PressEvent {
  return { ...press(), ...overrides } as PressEvent;
}

let storeActions: SelectionActions;

beforeEach(() => {
  storeActions = renderHook(() => useSelectionActions()).result.current;
  act(() => storeActions.clear());
});

describe('useRangeSelection', () => {
  it('plain press opens the item without touching selection', () => {
    const onOpen = vi.fn();
    const { result } = renderHook(() => useRangeSelection(IDS, onOpen));

    act(() => result.current(items[1], press()));
    expect(onOpen).toHaveBeenCalledWith(items[1]);
    expect(getSelectionSnapshot().selected.size).toBe(0);
  });

  it('cmd press toggles and moves the anchor; does not open', () => {
    const onOpen = vi.fn();
    const { result } = renderHook(() => useRangeSelection(IDS, onOpen));

    act(() => result.current(items[2], pressWith({ metaKey: true })));
    expect(getSelectionSnapshot().selected.has('c')).toBe(true);
    expect(getSelectionSnapshot().lastSelectedId).toBe('c');
    expect(onOpen).not.toHaveBeenCalled();

    act(() => result.current(items[2], pressWith({ ctrlKey: true })));
    expect(getSelectionSnapshot().selected.has('c')).toBe(false);
  });

  it('shift press selects the additive range from the anchor', () => {
    const { result } = renderHook(() => useRangeSelection(IDS));

    act(() => result.current(items[1], pressWith({ metaKey: true }))); // anchor = b
    act(() => result.current(items[3], pressWith({ shiftKey: true }))); // range b..d
    expect(Array.from(getSelectionSnapshot().selected).sort()).toEqual(['b', 'c', 'd']);

    // Reverse direction from the new anchor (d) also works.
    act(() => result.current(items[0], pressWith({ shiftKey: true }))); // range a..d
    expect(Array.from(getSelectionSnapshot().selected).sort()).toEqual(['a', 'b', 'c', 'd']);
  });

  it('shift press without an anchor (or with a vanished anchor) degrades to toggle', () => {
    const { result } = renderHook(() => useRangeSelection(IDS));

    act(() => result.current(items[2], pressWith({ shiftKey: true })));
    expect(Array.from(getSelectionSnapshot().selected)).toEqual(['c']);

    // Anchor id not in the current ordered list (e.g. filters changed).
    act(() => storeActions.clear());
    act(() => storeActions.add(['ghost']));
    act(() => result.current(items[4], pressWith({ shiftKey: true })));
    expect(getSelectionSnapshot().selected.has('e')).toBe(true);
  });
});

describe('explicit card selection controller', () => {
  it('opens modifier presses and never touches asset selection when omitted', () => {
    const onOpen = vi.fn();
    const { result } = renderHook(() => useCardPressHandler(IDS, onOpen));

    act(() => result.current(items[1], pressWith({ metaKey: true })));
    act(() => result.current(items[3], pressWith({ shiftKey: true })));

    expect(onOpen).toHaveBeenNthCalledWith(1, items[1]);
    expect(onOpen).toHaveBeenNthCalledWith(2, items[3]);
    expect(getSelectionSnapshot().selected.size).toBe(0);
  });

  it('preserves asset range semantics when the asset controller is supplied', () => {
    const onOpen = vi.fn();
    const { result } = renderHook(() => {
      const controller = useAssetRangeSelectionController<(typeof items)[number]>();
      return useCardPressHandler(IDS, onOpen, controller);
    });

    act(() => result.current(items[1], pressWith({ metaKey: true })));
    act(() => result.current(items[3], pressWith({ shiftKey: true })));

    expect([...getSelectionSnapshot().selected].sort()).toEqual(['b', 'c', 'd']);
    expect(onOpen).not.toHaveBeenCalled();
  });
});
