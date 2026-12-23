/**
 * Hands the focus back to the thread's message box after an approval card is answered.
 *
 * Answering a card takes its buttons away, and the focus they held drops to <body>. The
 * shown thread's composer registers how to focus itself; a card calls `useFocusComposerAfter`
 * with whether it is still waiting. A focus the person moved elsewhere is left alone.
 */
import { useCallback, useEffect, useRef } from 'react';

// The newest mounted composer is last; one that unmounts leaves the others in place.
const composers: (() => void)[] = [];

/** The shown composer's focus; returns the undo. */
export function registerComposerFocus(focus: () => void) {
  composers.push(focus);
  return () => {
    const at = composers.lastIndexOf(focus);
    if (at >= 0) composers.splice(at, 1);
  };
}

/** Focus the message box when the focus has fallen to the page, and only then. */
export function focusComposerIfLost(): void {
  const active = document.activeElement;
  if (!active || active === document.body) composers[composers.length - 1]?.();
}

/**
 * For a card the person answers here: call the returned `answered` when they press a
 * decision. Then, once `waiting` turns false or the card goes (the thread draws the answered
 * call as a plain tool step), `focusComposerIfLost` runs. A card that goes unanswered (the
 * thread switched, the run was cancelled) takes no focus.
 */
export function useFocusComposerAfter(waiting: boolean): () => void {
  const was = useRef(waiting);
  const pressed = useRef(false);
  useEffect(() => {
    if (was.current && !waiting && pressed.current) focusComposerIfLost();
    was.current = waiting;
  }, [waiting]);
  useEffect(
    () => () => {
      if (was.current && pressed.current) focusComposerIfLost();
    },
    []
  );
  return useCallback(() => {
    pressed.current = true;
  }, []);
}
