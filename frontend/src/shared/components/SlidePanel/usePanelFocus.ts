import { useEffect, useRef, type RefObject } from 'react';

interface UsePanelFocusOptions {
  isOpen: boolean;
  onClose: () => void;
  /**
   * Close when keyboard focus moves to an element outside the panel. For panels
   * drawn OVER the page, so Tab can never put focus on content the panel hides.
   */
  closeOnFocusOut: boolean;
}

/**
 * Focus management for a non-modal side panel.
 *
 * - On open, focus moves to the panel (unless the consumer already focused something
 *   inside it), so a keyboard or screen-reader user lands where the panel is.
 * - On close, focus returns to the element that had it when the panel opened —
 *   typically the button that opened it — but only when focus is still in the panel
 *   or nowhere. A user who tabbed or clicked elsewhere keeps the focus they chose.
 * - With ``closeOnFocusOut``, focus moving to an element outside the panel closes
 *   it, except when that element is the opener (its own press toggles the panel, and
 *   closing first would make that press reopen it).
 *
 * Non-modal on purpose: these panels sit beside or over a page the user keeps
 * working in, so focus is not trapped and the page is not made inert.
 */
export function usePanelFocus(
  panelRef: RefObject<HTMLElement | null>,
  { isOpen, onClose, closeOnFocusOut }: UsePanelFocusOptions
) {
  const openerRef = useRef<HTMLElement | null>(null);
  // Latest onClose without re-subscribing the focusout listener on every render.
  const onCloseRef = useRef(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (!isOpen) return;
    const panel = panelRef.current;
    if (!panel) return;

    const active = document.activeElement;
    openerRef.current = active instanceof HTMLElement && !panel.contains(active) ? active : null;
    if (!panel.contains(document.activeElement)) {
      panel.focus({ preventScroll: true });
    }

    return () => {
      const opener = openerRef.current;
      const now = document.activeElement;
      const focusLeftWithThePanel =
        now === null || now === document.body || !now.isConnected || panel.contains(now);
      if (opener?.isConnected && focusLeftWithThePanel) {
        opener.focus({ preventScroll: true });
      }
    };
  }, [isOpen, panelRef]);

  useEffect(() => {
    if (!isOpen || !closeOnFocusOut) return;
    const panel = panelRef.current;
    if (!panel) return;

    const handleFocusOut = (event: FocusEvent) => {
      const next = event.relatedTarget;
      // `null`: focus went to the page background or the browser chrome, not to a
      // control the panel could be hiding.
      if (!(next instanceof Node) || panel.contains(next)) return;
      if (openerRef.current?.contains(next)) return;
      onCloseRef.current();
    };
    panel.addEventListener('focusout', handleFocusOut);
    return () => panel.removeEventListener('focusout', handleFocusOut);
  }, [isOpen, closeOnFocusOut, panelRef]);
}
