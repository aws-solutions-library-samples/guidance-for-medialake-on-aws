/** Focus helpers for surfaces opened from state rather than by a trigger element. */

/** The element that has focus now, if it can take focus back later. */
export function currentFocus(): HTMLElement | null {
  const active = typeof document === 'undefined' ? null : document.activeElement;
  return active instanceof HTMLElement && active !== document.body ? active : null;
}

/**
 * Put focus back on `target` once an overlay has closed.
 *
 * The overlay keeps focus through its exit animation, unmounts, and its focus scope then
 * restores to whatever it saw first (here <body>), possibly after we moved focus. So for
 * a short window, whenever focus is on <body> or still inside the closing overlay
 * (`closing`, captured when the close starts), put it on `target`. Stop as soon as the
 * user focuses anything else, so nobody is pulled back.
 */
export function restoreFocusTo(
  target: HTMLElement | null | undefined,
  {
    closing = closingOverlay(),
    windowMs = 600,
  }: { closing?: Element | null; windowMs?: number } = {}
): void {
  if (!target) return;
  const until = Date.now() + windowMs;
  const step = () => {
    if (!target.isConnected) return;
    const active = document.activeElement;
    const free =
      !active ||
      active === document.body ||
      active === target ||
      (closing !== null && (closing.contains(active) || !closing.isConnected));
    if (!free) return; // the user moved on
    if (active !== target) target.focus({ preventScroll: true });
    if (Date.now() < until) setTimeout(step, 50);
  };
  setTimeout(step, 0);
}

/** The dialog that holds focus right now (the one being closed), if any. */
function closingOverlay(): Element | null {
  return document.activeElement?.closest('[role="dialog"], [role="alertdialog"]') ?? null;
}
