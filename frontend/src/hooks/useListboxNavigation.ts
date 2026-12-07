/**
 * One keyboard model for every combobox/listbox popup in the app.
 *
 * Extracted from `CommandPalette`, which had the correct model, and written so the search
 * bar's suggestion menu can share it rather than grow a second one. Two surfaces with two
 * hand-rolled keyboard models is how they drift: the search bar's slash menu shipped
 * **mouse-only** — no arrow keys, every option hardcoded `aria-selected={false}`, no
 * `aria-activedescendant` — while the palette three files away did it correctly.
 *
 * ## The rules, and why each is the way it is
 *
 * - **Clamped, not wrapping.** ArrowDown at the end stays at the end. Wrapping to the top
 *   from the bottom of a list the user is scanning downwards reads as a jump to a different
 *   list. (`CommandPalette` already clamped; the comment records it as deliberate.)
 * - **Nothing is active until the user moves, unless the caller asks otherwise.**
 *   `activeIndex` starts at `-1` by default, so the first Enter submits what was typed rather
 *   than silently running the top suggestion. A **palette** passes `initialActive: 'first'`
 *   instead — there every row is a destination, there is no raw input to submit, and Enter with
 *   nothing selected would do nothing. That single axis is the only genuine difference between
 *   the two surfaces, so it is a parameter rather than a second hook.
 * - **The active row scrolls into view** with `block: 'nearest'`, so a long list follows the
 *   keyboard without yanking the page.
 * - **Selection resets when the list changes.** An index held across a re-filter points at
 *   a different row than the one that was highlighted.
 *
 * The caller owns the DOM and the ARIA attributes; this hook owns only the index and the
 * key semantics, so it makes no assumption about markup.
 */

import { useCallback, useEffect, useRef, useState } from 'react';

export interface UseListboxNavigationArgs {
  /** Number of selectable rows currently rendered. */
  count: number;
  /**
   * Changes to this value reset the active row.
   *
   * Pass whatever identifies "a different list" — the query text, a filter token. An index
   * carried across a re-filter highlights a row the user never moved to.
   */
  resetKey?: unknown;
  /**
   * Where the active row sits before the user moves, and after a reset.
   *
   * - `'none'` (default) — nothing active, so the first Enter falls through to the caller. What
   *   a **search bar** needs: most queries are typed straight through and never touch the list,
   *   so a preselected top row would hijack Enter from the common case.
   * - `'first'` — the top row is active immediately. What a **command palette** needs: every row
   *   is a destination, there is no raw input to submit, and Enter with nothing selected would
   *   do nothing at all.
   *
   * This is the one axis on which the two surfaces genuinely differ, which is why it is a
   * parameter rather than two hooks.
   */
  initialActive?: 'none' | 'first';
  /** Commit the active row. Called by Enter only when a row is active. */
  onCommit: (index: number) => void;
  /** Enter with NO active row. Return `true` if handled, so the caller can submit raw input. */
  onCommitEmpty?: () => void;
  /** Escape, or Tab leaving the popup. */
  onDismiss?: () => void;
}

export interface UseListboxNavigationResult {
  /** Active row, or `-1` when none — the initial state and the state after a reset. */
  activeIndex: number;
  /** Point the active row at an index (for mouse hover parity). */
  setActiveIndex: (index: number) => void;
  /**
   * Attach to the INPUT, not the list: a combobox keeps DOM focus on the input and
   * advertises the active row through `aria-activedescendant`, so the caller must not move
   * focus into the popup.
   */
  onKeyDown: (event: React.KeyboardEvent) => void;
  /** Attach to the scrollable list element so the active row can be scrolled into view. */
  listRef: React.RefObject<HTMLElement | null>;
}

export function useListboxNavigation({
  count,
  resetKey,
  initialActive = 'none',
  onCommit,
  onCommitEmpty,
  onDismiss,
}: UseListboxNavigationArgs): UseListboxNavigationResult {
  const floor = initialActive === 'first' ? 0 : -1;
  const [activeIndex, setActiveIndex] = useState(floor);
  const listRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- resetting selection when the list identity changes
    setActiveIndex(floor);
  }, [resetKey, floor]);

  // A shrinking list can leave the index past the end (a keystroke narrowed the matches).
  useEffect(() => {
    if (activeIndex >= count) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- clamping to a list that just shrank
      setActiveIndex(count - 1);
    }
  }, [activeIndex, count]);

  useEffect(() => {
    if (activeIndex < 0) return;
    const row = listRef.current?.querySelector<HTMLElement>(`[data-index="${activeIndex}"]`);
    // Guarded, not assumed: scrolling the active row into view is an affordance, and an
    // environment without it (jsdom, and any host that stubs the DOM) must still be able to
    // navigate. An unguarded call throws from inside an effect and takes the popup down.
    if (typeof row?.scrollIntoView === 'function') {
      row.scrollIntoView({ block: 'nearest' });
    }
  }, [activeIndex]);

  const onKeyDown = useCallback(
    (event: React.KeyboardEvent) => {
      switch (event.key) {
        case 'ArrowDown':
          if (count === 0) return;
          event.preventDefault();
          setActiveIndex((prev) => (prev < count - 1 ? prev + 1 : prev));
          return;
        case 'ArrowUp':
          if (count === 0) return;
          event.preventDefault();
          // Down to `floor`, which is `-1` for a search bar — returning the user to their own
          // typed text without deleting a character — and `0` for a palette, where there is no
          // raw input to return to.
          setActiveIndex((prev) => (prev > floor ? prev - 1 : floor));
          return;
        case 'Enter':
          if (activeIndex >= 0 && activeIndex < count) {
            event.preventDefault();
            onCommit(activeIndex);
            return;
          }
          // No active row: leave the event alone so a form submit still fires. Typing
          // through a query must never be intercepted by a list the user ignored.
          onCommitEmpty?.();
          return;
        case 'Escape':
          if (!onDismiss) return;
          event.preventDefault();
          // The highlight goes with the popup. Dismissing is "I moved on", the same distinction
          // the Tab case below draws — and without this the row stayed armed, so an Enter arriving
          // before the popup's own state settled committed the row the user had just dismissed
          // instead of submitting what they typed.
          setActiveIndex(floor);
          onDismiss();
          return;
        case 'Tab':
          // Not prevented — Tab should still move focus. Dismissing without committing is
          // the difference between "I moved on" and "I chose the highlighted row".
          onDismiss?.();
          return;
        default:
          return;
      }
    },
    [activeIndex, count, floor, onCommit, onCommitEmpty, onDismiss]
  );

  return { activeIndex, setActiveIndex, onKeyDown, listRef };
}
