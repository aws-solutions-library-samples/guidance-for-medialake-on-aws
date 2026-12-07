/**
 * The shared combobox keyboard model.
 *
 * The behaviour under test is what the search bar's slash menu did NOT have: it shipped
 * mouse-only, with `aria-selected` hardcoded `false` and no active-descendant concept, three
 * files from a command palette that did it correctly. This hook is that model, extracted, so
 * there is one of it.
 *
 * The rule most worth pinning is that **nothing is active until the user moves**. A search bar
 * where the top suggestion were pre-selected would hijack Enter from the roughly three
 * quarters of queries that are typed straight through and never touch the list.
 */

import { describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { useListboxNavigation } from '../useListboxNavigation';

/** A KeyboardEvent stand-in that records whether the handler claimed the key. */
function keyEvent(key: string) {
  return { key, preventDefault: vi.fn() } as unknown as React.KeyboardEvent & {
    preventDefault: ReturnType<typeof vi.fn>;
  };
}

function press(result: { current: { onKeyDown: (e: React.KeyboardEvent) => void } }, key: string) {
  const event = keyEvent(key);
  act(() => result.current.onKeyDown(event));
  return event;
}

describe('useListboxNavigation', () => {
  it('starts with NO active row, so the first Enter submits raw input', () => {
    const onCommit = vi.fn();
    const onCommitEmpty = vi.fn();
    const { result } = renderHook(() =>
      useListboxNavigation({ count: 3, onCommit, onCommitEmpty })
    );

    expect(result.current.activeIndex).toBe(-1);
    const event = press(result, 'Enter');
    expect(onCommit).not.toHaveBeenCalled();
    expect(onCommitEmpty).toHaveBeenCalledOnce();
    // Not prevented: a form submit must still fire.
    expect(event.preventDefault).not.toHaveBeenCalled();
  });

  it('moves down and commits the active row', () => {
    const onCommit = vi.fn();
    const { result } = renderHook(() => useListboxNavigation({ count: 3, onCommit }));

    press(result, 'ArrowDown');
    expect(result.current.activeIndex).toBe(0);
    press(result, 'ArrowDown');
    expect(result.current.activeIndex).toBe(1);

    const event = press(result, 'Enter');
    expect(onCommit).toHaveBeenCalledWith(1);
    expect(event.preventDefault).toHaveBeenCalled();
  });

  it('clamps at the end rather than wrapping', () => {
    // Wrapping to the top from the bottom of a list being scanned downwards reads as a
    // jump to a different list.
    const { result } = renderHook(() => useListboxNavigation({ count: 2, onCommit: vi.fn() }));
    press(result, 'ArrowDown');
    press(result, 'ArrowDown');
    press(result, 'ArrowDown');
    expect(result.current.activeIndex).toBe(1);
  });

  it('ArrowUp from the first row returns to the typed text', () => {
    // Getting back to your own input without deleting a character.
    const { result } = renderHook(() => useListboxNavigation({ count: 2, onCommit: vi.fn() }));
    press(result, 'ArrowDown');
    expect(result.current.activeIndex).toBe(0);
    press(result, 'ArrowUp');
    expect(result.current.activeIndex).toBe(-1);
    press(result, 'ArrowUp');
    expect(result.current.activeIndex).toBe(-1);
  });

  it('does not claim arrow keys when the list is empty', () => {
    const { result } = renderHook(() => useListboxNavigation({ count: 0, onCommit: vi.fn() }));
    const event = press(result, 'ArrowDown');
    expect(event.preventDefault).not.toHaveBeenCalled();
    expect(result.current.activeIndex).toBe(-1);
  });

  it('resets the active row when the list identity changes', () => {
    const { result, rerender } = renderHook(
      ({ resetKey }: { resetKey: string }) =>
        useListboxNavigation({ count: 3, resetKey, onCommit: vi.fn() }),
      { initialProps: { resetKey: 'sun' } }
    );
    press(result, 'ArrowDown');
    expect(result.current.activeIndex).toBe(0);

    rerender({ resetKey: 'suns' });
    // An index carried across a re-filter points at a row the user never moved to.
    expect(result.current.activeIndex).toBe(-1);
  });

  it('clamps into a list that shrank under it', () => {
    const { result, rerender } = renderHook(
      ({ count }: { count: number }) => useListboxNavigation({ count, onCommit: vi.fn() }),
      { initialProps: { count: 5 } }
    );
    press(result, 'ArrowDown');
    press(result, 'ArrowDown');
    press(result, 'ArrowDown');
    expect(result.current.activeIndex).toBe(2);

    rerender({ count: 2 });
    expect(result.current.activeIndex).toBe(1);
  });

  it('dismisses on Escape and claims the key', () => {
    const onDismiss = vi.fn();
    const { result } = renderHook(() =>
      useListboxNavigation({ count: 3, onCommit: vi.fn(), onDismiss })
    );
    const event = press(result, 'Escape');
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(event.preventDefault).toHaveBeenCalled();
  });

  it('drops the highlight on Escape, so a following Enter submits', () => {
    // "I moved on" must not leave a row armed. Without this the highlight survived the dismiss,
    // and an Enter arriving before the popup's own state settled committed the row the user had
    // just dismissed instead of submitting what they typed.
    const onCommit = vi.fn();
    const onDismiss = vi.fn();
    const { result } = renderHook(() => useListboxNavigation({ count: 3, onCommit, onDismiss }));
    press(result, 'ArrowDown');
    expect(result.current.activeIndex).toBe(0);

    press(result, 'Escape');
    expect(result.current.activeIndex).toBe(-1);

    press(result, 'Enter');
    expect(onCommit).not.toHaveBeenCalled();
  });

  it('dismisses on Tab WITHOUT claiming it, so focus still moves', () => {
    // "I moved on" must not mean "I chose the highlighted row".
    const onCommit = vi.fn();
    const onDismiss = vi.fn();
    const { result } = renderHook(() => useListboxNavigation({ count: 3, onCommit, onDismiss }));
    press(result, 'ArrowDown');
    const event = press(result, 'Tab');
    expect(onDismiss).toHaveBeenCalledOnce();
    expect(onCommit).not.toHaveBeenCalled();
    expect(event.preventDefault).not.toHaveBeenCalled();
  });

  it('leaves unrelated keys alone', () => {
    const { result } = renderHook(() => useListboxNavigation({ count: 3, onCommit: vi.fn() }));
    const event = press(result, 'a');
    expect(event.preventDefault).not.toHaveBeenCalled();
    expect(result.current.activeIndex).toBe(-1);
  });

  it('lets the mouse set the active row, for hover parity with the keyboard', () => {
    const { result } = renderHook(() => useListboxNavigation({ count: 3, onCommit: vi.fn() }));
    act(() => result.current.setActiveIndex(2));
    expect(result.current.activeIndex).toBe(2);
  });
});

describe("initialActive: 'first' — the palette's variant", () => {
  /**
   * The one axis on which a palette and a search bar genuinely differ. Getting it wrong in
   * either direction is a real usability bug: a preselected search bar hijacks Enter from the
   * queries typed straight through, and an unselected palette does nothing on Enter.
   */
  it('preselects the top row', () => {
    const { result } = renderHook(() =>
      useListboxNavigation({ count: 3, initialActive: 'first', onCommit: vi.fn() })
    );
    expect(result.current.activeIndex).toBe(0);
  });

  it('commits on the first Enter, with no arrow press needed', () => {
    const onCommit = vi.fn();
    const onCommitEmpty = vi.fn();
    const { result } = renderHook(() =>
      useListboxNavigation({ count: 3, initialActive: 'first', onCommit, onCommitEmpty })
    );
    press(result, 'Enter');
    expect(onCommit).toHaveBeenCalledWith(0);
    expect(onCommitEmpty).not.toHaveBeenCalled();
  });

  it('does not go below the top row on ArrowUp — there is no raw input to return to', () => {
    const { result } = renderHook(() =>
      useListboxNavigation({ count: 3, initialActive: 'first', onCommit: vi.fn() })
    );
    press(result, 'ArrowUp');
    expect(result.current.activeIndex).toBe(0);
  });

  it('resets to the top row rather than to nothing', () => {
    const { result, rerender } = renderHook(
      ({ resetKey }: { resetKey: string }) =>
        useListboxNavigation({ count: 3, resetKey, initialActive: 'first', onCommit: vi.fn() }),
      { initialProps: { resetKey: 'a' } }
    );
    press(result, 'ArrowDown');
    expect(result.current.activeIndex).toBe(1);
    rerender({ resetKey: 'b' });
    expect(result.current.activeIndex).toBe(0);
  });
});
