/**
 * Collapse-all / expand-all that does not leave the card headers dead.
 *
 * The obvious implementation is a `forcedOpen: boolean | null` prop resolved as
 * `forcedOpen ?? localOpen`, and it has a bug the segment-metadata rail already
 * hit and worked around: once "collapse all" sets `forcedOpen = false`, the prop
 * wins forever, so clicking a card header flips `localOpen` with no visible
 * effect and `aria-expanded` is stuck reporting the wrong value. The control
 * looks broken because it is.
 *
 * The fix is to treat collapse-all as a COMMAND that fires once, not a state
 * that persists. The card adopts the commanded value when a new command arrives
 * and owns its disclosure the rest of the time. A nonce carries "this is a new
 * command", so pressing the same button twice re-applies it to cards the reader
 * reopened in between — which a bare boolean cannot express, since the second
 * press would not change it.
 */

import { useCallback, useState } from 'react';

/** A one-shot "set every card to `open`" instruction from a section toolbar. */
export interface DisclosureCommand {
  /** The state every card should adopt. */
  open: boolean;
  /** Bumped on every press, so a repeated press is still a NEW command. */
  nonce: number;
}

/**
 * Toolbar side: owns the command and the handlers to hand to
 * {@link PanelSectionToolbar}'s `onCollapseAll` / `onExpandAll`.
 */
export function useDisclosureCommander(): {
  command: DisclosureCommand | null;
  collapseAll: () => void;
  expandAll: () => void;
} {
  const [command, setCommand] = useState<DisclosureCommand | null>(null);

  const issue = useCallback((open: boolean) => {
    setCommand((previous) => ({ open, nonce: (previous?.nonce ?? 0) + 1 }));
  }, []);

  return {
    command,
    collapseAll: useCallback(() => issue(false), [issue]),
    expandAll: useCallback(() => issue(true), [issue]),
  };
}

/**
 * Card side: local disclosure that yields to a new command but is never pinned
 * by an old one.
 *
 * @param command    The section's current command, or null when none has fired.
 * @param defaultOpen Whether the card starts open.
 */
export function useDisclosureCommand(
  command: DisclosureCommand | null | undefined,
  defaultOpen: boolean
): { isOpen: boolean; setOpen: (open: boolean) => void; toggle: () => void } {
  const [isOpen, setOpen] = useState(defaultOpen);
  const [seenNonce, setSeenNonce] = useState(command?.nonce ?? 0);

  // Adjusted DURING RENDER on a prop change rather than in an effect: an effect
  // costs a second render pass and would paint the stale state first (React's
  // "adjusting state when a prop changes"; VersionDeck seeds deep-link focus the
  // same way).
  if (command != null && command.nonce !== seenNonce) {
    setSeenNonce(command.nonce);
    setOpen(command.open);
  }

  return {
    isOpen,
    setOpen,
    toggle: useCallback(() => setOpen((previous) => !previous), []),
  };
}
