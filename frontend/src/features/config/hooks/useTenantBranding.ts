/**
 * useTenantBranding
 *
 * Re-themes the console to the ACTIVE tenant's branding:
 * when the active tenant carries a `primaryColor`, it is applied as a
 * `--color-primary` override on `:root` so the whole surface picks up the
 * tenant's brand color. When the tenant has no brand color (or on switch to a
 * tenant without one), the override is removed and the base theme's primary
 * takes over again.
 *
 * This is intentionally a thin, reversible override layered on top of the theme
 * store (which owns named themes/profiles): it touches only the brand color +
 * its immediate derived tokens, never the theme selection, so a user's chosen
 * theme is preserved and the tenant brand simply tints the primary.
 */

import { useEffect } from 'react';
import { useActiveTenant } from '../api/configHooks';

// The primary token + the derived tokens that must move with it so hover/active
// /subtle states stay coherent under a brand color (mirrors theme-resolver).
const PRIMARY_VARS = [
  '--color-primary',
  '--color-primary-hover',
  '--color-primary-active',
] as const;

function isValidHex(value: string): boolean {
  return /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.test(value);
}

export function useTenantBranding(): void {
  const { data: activeTenant } = useActiveTenant();
  const primaryColor = activeTenant?.branding?.primaryColor ?? null;
  const appName = activeTenant?.branding?.appName ?? null;

  useEffect(() => {
    const root = document.documentElement;

    if (primaryColor && isValidHex(primaryColor)) {
      // Apply the brand color to the primary token + derived hover/active.
      // (Hover/active reuse the base color; a full palette derivation lives in
      // the theme-resolver — here we keep a minimal, reversible tint.)
      for (const varName of PRIMARY_VARS) {
        root.style.setProperty(varName, primaryColor);
      }
    } else {
      // No brand color for this tenant → drop the override so the base theme's
      // primary applies again (important on switch to an unbranded tenant).
      for (const varName of PRIMARY_VARS) {
        root.style.removeProperty(varName);
      }
    }

    return () => {
      // On unmount, always clear the override.
      for (const varName of PRIMARY_VARS) {
        root.style.removeProperty(varName);
      }
    };
  }, [primaryColor]);

  useEffect(() => {
    if (appName) {
      const previous = document.title;
      document.title = appName;
      return () => {
        document.title = previous;
      };
    }
    return undefined;
  }, [appName]);
}
