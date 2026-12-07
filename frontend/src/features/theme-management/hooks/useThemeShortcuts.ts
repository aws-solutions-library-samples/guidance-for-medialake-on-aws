/**
 * Global keyboard shortcuts for theme toggles.
 *
 * - Cmd/Ctrl+Shift+D: Toggle color mode (light/dark)
 * - Cmd/Ctrl+Shift+G: Toggle "Reduce effects" (flatter surfaces, less blur)
 */

import { useEffect } from 'react';
import { useThemeActions, useReduceEffects } from '@/stores/themeStore';

export function useThemeShortcuts() {
  const { toggleColorMode, setReduceEffects } = useThemeActions();
  const reduceEffects = useReduceEffects();

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      const isModifier = event.metaKey || event.ctrlKey;
      if (!isModifier || !event.shiftKey) return;

      if (event.key === 'D' || event.key === 'd') {
        event.preventDefault();
        toggleColorMode();
      }

      if (event.key === 'G' || event.key === 'g') {
        event.preventDefault();
        setReduceEffects(!reduceEffects);
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [toggleColorMode, setReduceEffects, reduceEffects]);
}
