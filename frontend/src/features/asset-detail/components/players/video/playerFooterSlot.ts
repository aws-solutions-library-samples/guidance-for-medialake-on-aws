/**
 * The row directly under the player box, for status a player shows ABOUT its media
 * (where the store's media begins, Live / Stalled, which file is loaded).
 *
 * Nothing is drawn over the picture: an overlay inside the player box either sits on
 * Omakase's control bar or takes height from a box sized to the picture's shape, and
 * both left the bottom controls unreachable. `VideoStage` mounts the row and gives its
 * height back to the layout; a player portals into it. Null outside a `VideoStage`, where
 * the player renders the same row in flow below its own box instead.
 */

import { createContext, useContext } from 'react';

export const PlayerFooterSlotContext = createContext<HTMLDivElement | null>(null);

/** The element under the player box to portal status into, or null when there is none. */
export function usePlayerFooterSlot(): HTMLDivElement | null {
  return useContext(PlayerFooterSlotContext);
}
