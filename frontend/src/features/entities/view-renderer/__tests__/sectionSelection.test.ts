/**
 * `useSectionSelection`'s two invariants.
 *
 * Both are the kind of thing that looks like an over-cautious `useEffect` until it is removed:
 *
 * 1. **A selection may not outlive its rows.** A filter change or a page turn replaces the row
 *    set, and a selection that survived it would send a workflow asset ids the reader can no
 *    longer see — worse here than in an ordinary table, because the payload is handed to a
 *    pipeline that will act on it.
 * 2. **No offered action means no selection.** When the server offers no `selection` slot the
 *    checkbox column does not render, so a lingering selection is invisible AND unreachable.
 *
 * Tested through the hook rather than through a section, because both invariants are about
 * TRANSITIONS — the row set changing, the offer disappearing — and driving those through a
 * mounted `asset-table` means re-mocking a section read to prove a `filter` call.
 */

import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { useSectionSelection } from '../assets/useSectionSelection';

describe('useSectionSelection', () => {
  it('starts empty and ticks in the order the reader ticked', () => {
    const { result } = renderHook(() => useSectionSelection(['a', 'b', 'c'], true));

    expect(result.current.selected).toEqual([]);

    act(() => result.current.toggle('c', true));
    act(() => result.current.toggle('a', true));

    // Tick order, not row order: the payload should read the way the reader built it.
    expect(result.current.selected).toEqual(['c', 'a']);
    expect(result.current.isSelected('c')).toBe(true);
    expect(result.current.isSelected('b')).toBe(false);
  });

  it('un-ticks', () => {
    const { result } = renderHook(() => useSectionSelection(['a', 'b'], true));
    act(() => result.current.toggle('a', true));
    act(() => result.current.toggle('b', true));
    act(() => result.current.toggle('a', false));

    expect(result.current.selected).toEqual(['b']);
  });

  it('is idempotent — ticking twice does not double the id', () => {
    const { result } = renderHook(() => useSectionSelection(['a'], true));
    act(() => result.current.toggle('a', true));
    act(() => result.current.toggle('a', true));

    expect(result.current.selected).toEqual(['a']);
  });

  it('clears on demand', () => {
    const { result } = renderHook(() => useSectionSelection(['a', 'b'], true));
    act(() => result.current.toggle('a', true));
    act(() => result.current.clear());

    expect(result.current.selected).toEqual([]);
  });

  it('PRUNES ids that are no longer on screen', () => {
    const { result, rerender } = renderHook(
      ({ ids }: { ids: string[] }) => useSectionSelection(ids, true),
      { initialProps: { ids: ['a', 'b', 'c'] } }
    );
    act(() => result.current.toggle('a', true));
    act(() => result.current.toggle('c', true));

    // A filter change: `c` is gone from the rows.
    rerender({ ids: ['a', 'b'] });

    expect(result.current.selected).toEqual(['a']);
  });

  /**
   * Pruned, NOT cleared. Expanding the preview is the common case — "show more" must not
   * discard what a reader already ticked, which a blanket reset on any row-set change would.
   */
  it('keeps existing ticks when rows are ADDED', () => {
    const { result, rerender } = renderHook(
      ({ ids }: { ids: string[] }) => useSectionSelection(ids, true),
      { initialProps: { ids: ['a', 'b'] } }
    );
    act(() => result.current.toggle('b', true));

    rerender({ ids: ['a', 'b', 'c', 'd'] });

    expect(result.current.selected).toEqual(['b']);
  });

  it('empties the selection when the rows go away entirely', () => {
    const { result, rerender } = renderHook(
      ({ ids }: { ids: string[] }) => useSectionSelection(ids, true),
      { initialProps: { ids: ['a'] } }
    );
    act(() => result.current.toggle('a', true));

    rerender({ ids: [] });

    expect(result.current.selected).toEqual([]);
  });

  /**
   * A NEW ARRAY with the same contents must not disturb anything.
   *
   * `useAssetSection` returns a fresh array every render, so a dependency on the array's
   * identity would re-run the prune on every render — a wasted commit at best and a render
   * loop at worst. The hook joins the ids into a primitive for exactly this reason, and this
   * row is what proves the join is load-bearing.
   */
  it('does not disturb the selection when the row array is a new reference', () => {
    const { result, rerender } = renderHook(
      ({ ids }: { ids: string[] }) => useSectionSelection(ids, true),
      { initialProps: { ids: ['a', 'b'] } }
    );
    act(() => result.current.toggle('a', true));
    const before = result.current.selected;

    // A FRESH array with the same contents, which is what `useAssetSection` hands over on
    // every render. The hook joins the ids into a change key for exactly this reason, so the
    // derivation must not recompute and must not hand out a new reference.
    rerender({ ids: ['a', 'b'] });

    expect(result.current.selected).toEqual(['a']);
    expect(result.current.selected).toBe(before);
  });

  /**
   * A tick made while DISABLED must not appear when the offer returns.
   *
   * The complement of "restores the tick when the offer comes back" below, and the row that
   * makes `toggle`'s `isEnabled` guard falsifiable: with the guard the spurious tick was never
   * recorded, without it `ticked` holds it and the derivation surfaces it the moment the offer
   * comes back. A tick from a control that does not exist is not a reader's intent.
   */
  it('does not resurrect a tick that was made while disabled', () => {
    const { result, rerender } = renderHook(
      ({ enabled }: { enabled: boolean }) => useSectionSelection(['a', 'b'], enabled),
      { initialProps: { enabled: false } }
    );
    act(() => result.current.toggle('a', true));
    expect(result.current.selected).toEqual([]);

    rerender({ enabled: true });

    expect(result.current.selected).toEqual([]);
  });

  it('clears when the offer disappears', () => {
    const { result, rerender } = renderHook(
      ({ enabled }: { enabled: boolean }) => useSectionSelection(['a', 'b'], enabled),
      { initialProps: { enabled: true } }
    );
    act(() => result.current.toggle('a', true));
    expect(result.current.selected).toEqual(['a']);

    // A republish, or the bound workflow being deleted.
    rerender({ enabled: false });

    expect(result.current.selected).toEqual([]);
    expect(result.current.isEnabled).toBe(false);
  });

  it('refuses a tick while disabled, not merely clearing it afterwards', () => {
    const { result } = renderHook(() => useSectionSelection(['a'], false));
    act(() => result.current.toggle('a', true));

    /*
      `toggle` itself is gated, not just the effect. The effect's deps are
      `[visibleKey, isEnabled]`, so it clears on the TRANSITION into disabled and would not
      re-run for a tick that happened while already disabled — that id would have stuck. No
      control can currently make that call, which is exactly why the hole would have gone
      unnoticed.
    */
    expect(result.current.selected).toEqual([]);
  });

  it('restores the tick when the offer comes back', () => {
    const { result, rerender } = renderHook(
      ({ enabled }: { enabled: boolean }) => useSectionSelection(['a', 'b'], enabled),
      { initialProps: { enabled: true } }
    );
    act(() => result.current.toggle('a', true));
    rerender({ enabled: false });
    expect(result.current.selected).toEqual([]);

    rerender({ enabled: true });

    /*
      Deliberate, and safe. While the offer was gone the DERIVED selection was empty, so
      nothing could be launched; when the column returns the tick is visible again rather than
      silently discarded. Losing a reader's work to somebody else's republish would be worse
      than restoring a tick they can see.
    */
    expect(result.current.selected).toEqual(['a']);
  });

  /**
   * An id containing the joiner must still be found.
   *
   * The hook joins ids with `\u0000` to build a change-detection key. The tempting
   * implementation splits that key back apart to build the lookup set — one line shorter, and
   * wrong: a composite id would split into two, never be found, and a legitimate selection
   * would be silently pruned. The set is built from the ARRAY instead, and this row is what
   * keeps that true.
   */
  it('finds an id that looks like two joined ids', () => {
    const odd = 'a\u0000b';
    const { result } = renderHook(() => useSectionSelection([odd], true));
    act(() => result.current.toggle(odd, true));

    expect(result.current.selected).toEqual([odd]);
  });
});
