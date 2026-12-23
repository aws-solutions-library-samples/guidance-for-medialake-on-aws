/**
 * Whether the open Space draws its own `main` landmark (`fullHeight` export of the Space's entry
 * module, read like `perPageNotice`); the frame's area then gives up its role.
 *
 * A tiny external store, not a context: the frame (`SpaceFrame`) and the Space's claim live in
 * different places of the tree. The claim (`ClaimFullHeight`) sets it in a layout effect, so the
 * frame is right in the first paint of the Space's own content, and clears it when the Space
 * unmounts.
 */
import { useSyncExternalStore } from 'react';

let fullHeight = false;
const listeners = new Set<() => void>();

export function setFullHeightFrame(next: boolean): void {
  if (fullHeight === next) return;
  fullHeight = next;
  listeners.forEach((l) => l());
}

const subscribe = (l: () => void) => {
  listeners.add(l);
  return () => listeners.delete(l);
};

/** True while the open Space has the full-height frame. */
export function useFullHeightFrame(): boolean {
  return useSyncExternalStore(
    subscribe,
    () => fullHeight,
    () => false
  );
}
