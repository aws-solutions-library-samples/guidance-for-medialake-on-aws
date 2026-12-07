/**
 * Which modifier key the user's platform calls "command", for shortcut labels.
 *
 * The keyboard handling itself does not need this: `useGlobalShortcut` accepts ⌘ or Ctrl
 * (`metaKey || ctrlKey`). Only the LABEL differs, so a Mac shows `⌘I` and Windows and Linux
 * show `Ctrl+I`.
 *
 * `navigator.userAgentData.platform` is read first because `navigator.platform` is
 * deprecated. Neither exists in every browser, so the user agent string is the last resort.
 */

interface NavigatorLike {
  platform?: string;
  userAgent?: string;
  userAgentData?: { platform?: string };
}

const APPLE = /mac|iphone|ipad|ipod/i;

/** True on macOS and iOS. `nav` is a seam for tests; it defaults to the browser's. */
export function isApplePlatform(
  nav: NavigatorLike | undefined = typeof navigator === 'undefined'
    ? undefined
    : (navigator as NavigatorLike)
): boolean {
  if (!nav) return false;
  const hint = nav.userAgentData?.platform || nav.platform || nav.userAgent || '';
  return APPLE.test(hint);
}

export interface ShortcutParts {
  /** Hold Shift as well. */
  shift?: boolean;
}

/**
 * The label for a ⌘/Ctrl chord: `⌘I` / `⌘⇧N` on Apple, `Ctrl+I` / `Ctrl+Shift+N` elsewhere.
 *
 * Apple writes modifiers as glued symbols; Windows and Linux write words joined by `+`.
 */
export function modShortcutLabel(
  key: string,
  { shift = false }: ShortcutParts = {},
  apple: boolean = isApplePlatform()
): string {
  const letter = key.length === 1 ? key.toUpperCase() : key;
  if (apple) return `\u2318${shift ? '\u21e7' : ''}${letter}`;
  return ['Ctrl', shift ? 'Shift' : null, letter].filter(Boolean).join('+');
}
