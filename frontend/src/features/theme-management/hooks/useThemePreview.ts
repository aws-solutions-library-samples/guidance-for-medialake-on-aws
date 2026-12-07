/**
 * Live preview hook for theme system.
 *
 * Provides preview/revert/isPreviewing for hover-to-preview on
 * ThemePreviewCards and real-time updates in ThemeProfileEditor.
 */

import { useCallback, useRef } from 'react';
import { resolveTheme } from '@/config/theme-resolver';
import { useThemeActions, useIsPreviewing, builtInThemes } from '@/stores/themeStore';
import type {
  BuiltInThemeId,
  CustomThemeProfile,
  AdminTheme,
  ColorMode,
} from '@/config/theme-types';
import { isBuiltInThemeId } from '@/config/theme-types';

export interface UseThemePreviewReturn {
  /** Apply a temporary preview — does NOT commit to store */
  preview: (
    input:
      | { tier: 'builtin'; themeId: BuiltInThemeId }
      | { tier: 'custom'; profile: CustomThemeProfile }
      | { tier: 'admin'; adminTheme: AdminTheme },
    colorMode: ColorMode,
    reduceEffects: boolean
  ) => void;
  /** Revert to the committed theme */
  revert: () => void;
  /** Whether a preview is currently active */
  isPreviewing: boolean;
}

const DEBOUNCE_MS = 50;

export function useThemePreview(): UseThemePreviewReturn {
  const { setPreviewTheme } = useThemeActions();
  const isPreviewing = useIsPreviewing();
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const preview = useCallback(
    (
      input:
        | { tier: 'builtin'; themeId: BuiltInThemeId }
        | { tier: 'custom'; profile: CustomThemeProfile }
        | { tier: 'admin'; adminTheme: AdminTheme },
      colorMode: ColorMode,
      reduceEffects: boolean
    ) => {
      if (timerRef.current) clearTimeout(timerRef.current);

      timerRef.current = setTimeout(() => {
        let resolved;

        if (input.tier === 'builtin' && isBuiltInThemeId(input.themeId)) {
          resolved = resolveTheme(
            { tier: 'builtin', theme: builtInThemes[input.themeId] },
            colorMode,
            reduceEffects
          );
        } else if (input.tier === 'custom') {
          resolved = resolveTheme(
            { tier: 'custom', profile: input.profile, builtInThemes },
            colorMode,
            reduceEffects
          );
        } else if (input.tier === 'admin') {
          resolved = resolveTheme(
            { tier: 'admin', adminTheme: input.adminTheme, builtInThemes },
            colorMode,
            reduceEffects
          );
        }

        if (resolved) {
          setPreviewTheme(resolved);
        }
      }, DEBOUNCE_MS);
    },
    [setPreviewTheme]
  );

  const revert = useCallback(() => {
    if (timerRef.current) clearTimeout(timerRef.current);
    setPreviewTheme(null);
  }, [setPreviewTheme]);

  return { preview, revert, isPreviewing };
}
