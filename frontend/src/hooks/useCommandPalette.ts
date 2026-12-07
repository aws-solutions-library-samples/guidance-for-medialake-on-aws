import { useIsCommandPaletteOpen, useLayoutActions } from '@/features/layout/store';
import { useGlobalShortcut } from './useGlobalShortcuts';

/**
 * The command palette's shortcut and open state.
 *
 * `⌘K` / `Ctrl+K` toggles the palette and **nothing else**. It used to be claimed twice — this
 * hook toggled the palette while `SearchInput` independently focused the top-bar input from its
 * own `window` listener, so both ran on every press. They are different surfaces: the palette is
 * a modal that blends navigation, actions and content; the search bar is an in-context composer.
 * Focusing the bar is now `/`, registered by the bar itself through the same registry, which is
 * what makes a future third claim on either chord an error rather than a race.
 *
 * `allowInInput` is on because a modified chord should reach the palette from anywhere,
 * including mid-typing — that is the point of a global palette.
 */
export function useCommandPalette() {
  const isOpen = useIsCommandPaletteOpen();
  const { openCommandPalette, closeCommandPalette, toggleCommandPalette } = useLayoutActions();

  useGlobalShortcut({
    key: 'k',
    mod: true,
    allowInInput: true,
    description: 'Open the command palette',
    handler: toggleCommandPalette,
  });

  return {
    isOpen,
    open: openCommandPalette,
    close: closeCommandPalette,
    toggle: toggleCommandPalette,
  };
}
