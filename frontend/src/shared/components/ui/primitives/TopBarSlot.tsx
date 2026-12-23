/**
 * TopBarSlot — lets a screen put its own controls in the centre of a top bar it does not own.
 *
 * The bar renders `<TopBarSlotOutlet />` where the slot goes; anything below it in the tree
 * renders `<TopBarSlot>…</TopBarSlot>`, and the children appear in the outlet while that
 * component is mounted (through a portal, so they keep the caller's context). With no
 * provider, or no outlet on screen, `TopBarSlot` renders nothing. Compact by construction: the
 * outlet is a single row that centres its content, never grows the bar and clips sideways.
 */

import { createContext, useContext, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { clsx } from 'clsx';

interface SlotState {
  target: HTMLElement | null;
  setTarget: (el: HTMLElement | null) => void;
}

const TopBarSlotContext = createContext<SlotState | null>(null);

export function TopBarSlotProvider({ children }: { children: ReactNode }) {
  const [target, setTarget] = useState<HTMLElement | null>(null);
  return (
    <TopBarSlotContext.Provider value={{ target, setTarget }}>
      {children}
    </TopBarSlotContext.Provider>
  );
}

export interface TopBarSlotOutletProps {
  className?: string;
  /** Accessible name of the region that holds the slot's controls. */
  'aria-label'?: string;
}

/** Where the slot's content appears. Rendered once, by the bar. */
export function TopBarSlotOutlet({ className, ...props }: TopBarSlotOutletProps) {
  const state = useContext(TopBarSlotContext);
  return (
    <div
      ref={state?.setTarget}
      role="group"
      data-slot="top-bar-centre"
      className={clsx(
        // `overflow-x: clip` keeps whatever is in the slot inside its box sideways; the vertical
        // axis stays open so a menu or list that hangs from the content can still show.
        'flex min-w-0 flex-1 items-center justify-center gap-2 h-full overflow-x-clip px-0.5',
        className
      )}
      {...props}
    />
  );
}

/** Fills the bar's centre slot while mounted. */
export function TopBarSlot({ children }: { children: ReactNode }) {
  const state = useContext(TopBarSlotContext);
  if (!state?.target) return null;
  return createPortal(children, state.target);
}
