/**
 * CardInteractionContext — shared hover/focus state for card slots.
 *
 * Published by CardRoot; consumed by CardMedia (hover previews),
 * CardActionBar / CardSelectionCheckbox / CardOverlay (hover reveal)
 * without prop drilling.
 */

import { createContext, useContext } from 'react';

export interface CardInteractionState {
  isHovered: boolean;
  isFocused: boolean;
}

const CardInteractionContext = createContext<CardInteractionState>({
  isHovered: false,
  isFocused: false,
});

export const CardInteractionProvider = CardInteractionContext.Provider;

/** Hover/focus state of the enclosing CardRoot. */
export function useCardInteraction(): CardInteractionState {
  return useContext(CardInteractionContext);
}
