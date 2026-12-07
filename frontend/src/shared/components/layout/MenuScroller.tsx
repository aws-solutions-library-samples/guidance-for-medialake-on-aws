/**
 * MenuScroller — the shared scroll container for navigation menus.
 *
 * Wrap any vertically-stacked menu in this and it scrolls when it no longer fits
 * (short viewport, long section, zoomed-in browser), with a themed hairline
 * scrollbar and the current page kept in view. Used by the primary icon rail,
 * the tenant/platform secondary lanes, and the settings panel; any new menu
 * should use it too rather than hand-rolling `overflow-y-auto`.
 *
 * See `@/hooks/useMenuScroller` for what the behaviour is and why it is shared.
 */

import { useCallback, useRef } from 'react';
import { clsx } from 'clsx';
import { MENU_SCROLLER_CLASS, useMenuScroller } from '@/hooks/useMenuScroller';

export interface MenuScrollerProps extends React.HTMLAttributes<HTMLElement> {
  /**
   * Element to render. Use `nav` when the menu is a navigation landmark in its
   * own right; `div` when the landmark lives further up (or the menu is a
   * secondary lane inside one).
   */
  as?: 'div' | 'nav';
  /**
   * Optional handle on the scrolling element, for callers that need to measure
   * it. This is a normal prop rather than `ref` so a single `HTMLElement` type
   * works for both element choices.
   */
  scrollRef?: React.RefObject<HTMLElement | null>;
}

export function MenuScroller({
  as: Element = 'div',
  scrollRef,
  className,
  children,
  ...rest
}: MenuScrollerProps) {
  const innerRef = useRef<HTMLElement | null>(null);

  const attachRef = useCallback(
    (node: HTMLElement | null) => {
      innerRef.current = node;
      if (scrollRef) scrollRef.current = node;
    },
    [scrollRef]
  );

  useMenuScroller(innerRef);

  return (
    <Element ref={attachRef} className={clsx(MENU_SCROLLER_CLASS, className)} {...rest}>
      {children}
    </Element>
  );
}
