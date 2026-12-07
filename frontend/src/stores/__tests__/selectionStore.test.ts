/**
 * Selection Store — semantics tests.
 *
 * Validates: toggle/add/remove/selectRange/clear semantics + anchor
 * (lastSelectedId) bookkeeping used by shift-range selection.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import {
  useIsSelected,
  useSelectedIds,
  useSelectionCount,
  useLastSelectedId,
  useSelectionActions,
  getSelectionSnapshot,
  type SelectionActions,
} from '../selectionStore';

let a: SelectionActions;

beforeEach(() => {
  a = renderHook(() => useSelectionActions()).result.current;
  act(() => a.clear());
});

describe('selectionStore', () => {
  it('toggle adds then removes an id, updating the anchor', () => {
    act(() => a.toggle('a'));
    expect(getSelectionSnapshot().selected.has('a')).toBe(true);
    expect(getSelectionSnapshot().lastSelectedId).toBe('a');

    act(() => a.toggle('a'));
    expect(getSelectionSnapshot().selected.has('a')).toBe(false);
    // Anchor stays on the last interacted id even after deselection —
    // shift-clicking after a cmd-deselect still ranges from that point.
    expect(getSelectionSnapshot().lastSelectedId).toBe('a');
  });

  it('add is idempotent and moves the anchor to the last added id', () => {
    act(() => a.add(['a', 'b']));
    act(() => a.add(['b', 'c']));
    const snap = getSelectionSnapshot();
    expect(Array.from(snap.selected).sort()).toEqual(['a', 'b', 'c']);
    expect(snap.lastSelectedId).toBe('c');
  });

  it('remove clears the anchor only when the anchor was removed', () => {
    act(() => a.add(['a', 'b']));
    act(() => a.remove(['a']));
    expect(getSelectionSnapshot().lastSelectedId).toBe('b');
    act(() => a.remove(['b']));
    expect(getSelectionSnapshot().lastSelectedId).toBeNull();
  });

  it('selectRange is additive (does not clear the existing selection)', () => {
    act(() => a.toggle('x'));
    act(() => a.selectRange(['a', 'b', 'c']));
    const snap = getSelectionSnapshot();
    expect(Array.from(snap.selected).sort()).toEqual(['a', 'b', 'c', 'x']);
    expect(snap.lastSelectedId).toBe('c');
  });

  it('clear empties selection and anchor', () => {
    act(() => a.add(['a', 'b']));
    act(() => a.clear());
    const snap = getSelectionSnapshot();
    expect(snap.selected.size).toBe(0);
    expect(snap.lastSelectedId).toBeNull();
  });

  it('empty-array add/remove/selectRange are no-ops', () => {
    act(() => a.toggle('a'));
    const before = getSelectionSnapshot();
    act(() => {
      a.add([]);
      a.remove([]);
      a.selectRange([]);
    });
    const after = getSelectionSnapshot();
    expect(after.selected).toBe(before.selected); // same reference — no state churn
    expect(after.lastSelectedId).toBe('a');
  });

  describe('selector hooks', () => {
    it('useIsSelected reflects membership per id', () => {
      const { result } = renderHook(() => useIsSelected('a'));
      expect(result.current).toBe(false);
      act(() => a.toggle('a'));
      expect(result.current).toBe(true);
    });

    it('useSelectedIds and useSelectionCount stay consistent', () => {
      const ids = renderHook(() => useSelectedIds());
      const count = renderHook(() => useSelectionCount());
      act(() => a.add(['a', 'b', 'c']));
      expect([...ids.result.current].sort()).toEqual(['a', 'b', 'c']);
      expect(count.result.current).toBe(3);
    });

    it('useLastSelectedId tracks the anchor', () => {
      const { result } = renderHook(() => useLastSelectedId());
      act(() => a.toggle('z'));
      expect(result.current).toBe('z');
    });
  });
});
