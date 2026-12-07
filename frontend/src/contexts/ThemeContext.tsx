/**
 * ThemeProvider — thin wrapper that subscribes to the Zustand theme store,
 * applies CSS variables to :root, and manages document classes.
 *
 * All consumers should use store hooks directly: useColorMode(),
 * useReduceEffects(), useActiveThemeId(), useThemeActions(), etc.
 * from '@/stores/themeStore'.
 */

import React, { useEffect } from 'react';
import { themes, type ThemeName } from '@/config/themes';
import { useEffectiveTheme } from '@/stores/themeStore';
import { resolveToCSS, applyThemeToDOM } from '@/config/theme-resolver';

// ThemeProvider

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  const effectiveTheme = useEffectiveTheme();

  // Apply CSS variables whenever the effective theme changes
  useEffect(() => {
    if (!effectiveTheme) return;

    const root = document.documentElement;

    // Update document classes
    const allThemeNames = Object.keys(themes) as ThemeName[];
    root.classList.remove('light', 'dark', 'solid', ...allThemeNames);
    root.classList.add(effectiveTheme.colorMode);

    // Sync native UA color-scheme so scrollbars, form controls, and the
    // viewport background render with the correct light/dark styling.
    //
    // The `<input type="date">` picker glyph needs the same treatment but cannot get
    // it from here: CSS custom properties do not inherit across the UA shadow
    // boundary, so handing the filter down as a variable resolves to nothing. It is
    // keyed off the `.dark` class added above instead — see the date/time field block
    // in index.css.
    root.style.colorScheme = effectiveTheme.colorMode === 'light' ? 'light' : 'dark';

    // Add theme name class if it's a built-in theme
    if (allThemeNames.includes(effectiveTheme.id as ThemeName)) {
      root.classList.add(effectiveTheme.id as ThemeName);
    }

    // Add solid class when in solid mode
    if (effectiveTheme.visualMode === 'solid') {
      root.classList.add('solid');
    }

    // Mirror experience attributes as data-* so components (cards, chrome,
    // tables, dialogs, nav) can adopt per-theme behavior via CSS selectors
    // or Tailwind arbitrary variants without new tokens.
    const { experience } = effectiveTheme;
    root.dataset.density = experience.density;
    root.dataset.surfaceStyle = experience.surfaceStyle;
    root.dataset.chromeGlass = experience.chromeGlassLevel;
    root.dataset.shadowProfile = experience.shadowProfile;
    root.dataset.motion = experience.motionProfile;
    root.dataset.typographyMood = experience.typographyMood;

    // Resolve to CSS variables and apply. Split-channel tokens
    // (--surface-bg-rgb/-alpha, elevated inner shadow, bottom shadow) are
    // emitted by resolveToCSS itself, so this is the single write path.
    const cssVars = resolveToCSS(effectiveTheme);
    applyThemeToDOM(cssVars);
  }, [effectiveTheme]);

  return <>{children}</>;
}
