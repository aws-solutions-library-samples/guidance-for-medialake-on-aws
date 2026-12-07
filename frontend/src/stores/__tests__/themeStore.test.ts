/**
 * Tests for the Zustand theme store.
 *
 * Covers: selection, mode toggles, custom profile CRUD, undo, preview.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import {
  useActiveThemeId,
  useActiveTier,
  useColorMode,
  useReduceEffects,
  useResolvedTheme,
  usePreviewTheme,
  useCustomProfiles,
  usePreviousTheme,
  useIsGlass,
  useIsPreviewing,
  useThemeActions,
} from '../themeStore';

describe('themeStore', () => {
  beforeEach(() => {
    // Reset store to defaults
    const { result } = renderHook(() => useThemeActions());
    const { result: profiles } = renderHook(() => useCustomProfiles());
    act(() => {
      // Delete all custom profiles
      for (const p of profiles.current) {
        result.current.deleteProfile(p.id);
      }
      // Back to the product default (slate) — the store's initial state.
      result.current.selectBuiltInTheme('slate');
      result.current.setColorMode('dark');
      result.current.setReduceEffects(false);
      result.current.setPreviewTheme(null);
    });
  });

  describe('initial state', () => {
    it('has slate as default theme', () => {
      const { result } = renderHook(() => useActiveThemeId());
      expect(result.current).toBe('slate');
    });

    it('has resolved theme after initialization', () => {
      const { result } = renderHook(() => useResolvedTheme());
      expect(result.current).not.toBeNull();
      expect(result.current?.id).toBe('slate');
    });
  });

  describe('theme selection', () => {
    it('selectBuiltInTheme changes active theme', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: themeId } = renderHook(() => useActiveThemeId());
      const { result: tier } = renderHook(() => useActiveTier());

      act(() => actions.current.selectBuiltInTheme('neon'));

      expect(themeId.current).toBe('neon');
      expect(tier.current).toBe('builtin');
    });

    it('selectBuiltInTheme saves previousTheme for undo', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: prev } = renderHook(() => usePreviousTheme());

      act(() => actions.current.selectBuiltInTheme('neon'));

      expect(prev.current).not.toBeNull();
      expect(prev.current?.themeId).toBe('slate');
    });

    it('selectBuiltInTheme resolves the new theme', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: resolved } = renderHook(() => useResolvedTheme());

      act(() => actions.current.selectBuiltInTheme('brutalist'));

      expect(resolved.current?.id).toBe('brutalist');
      expect(resolved.current?.tier).toBe('builtin');
    });
  });

  describe('mode toggles', () => {
    it('toggleColorMode switches between light and dark', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: mode } = renderHook(() => useColorMode());

      act(() => actions.current.setColorMode('dark'));
      expect(mode.current).toBe('dark');

      act(() => actions.current.toggleColorMode());
      expect(mode.current).toBe('light');

      act(() => actions.current.toggleColorMode());
      expect(mode.current).toBe('dark');
    });

    it('setReduceEffects changes the setting and the resolved surface tier', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: reduce } = renderHook(() => useReduceEffects());
      const { result: isGlass } = renderHook(() => useIsGlass());

      // Slate (glass tier): reduced effects resolves the solid tier.
      act(() => actions.current.setReduceEffects(true));
      expect(reduce.current).toBe(true);
      expect(isGlass.current).toBe(false);

      act(() => actions.current.setReduceEffects(false));
      expect(reduce.current).toBe(false);
      expect(isGlass.current).toBe(true);
    });

    it('mode toggles trigger re-resolution', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: resolved } = renderHook(() => useResolvedTheme());

      act(() => actions.current.setColorMode('light'));
      expect(resolved.current?.colorMode).toBe('light');

      act(() => actions.current.setColorMode('dark'));
      expect(resolved.current?.colorMode).toBe('dark');
    });
  });

  describe('undo', () => {
    it('revertToPreviousTheme restores previous state', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: themeId } = renderHook(() => useActiveThemeId());

      act(() => actions.current.selectBuiltInTheme('neon'));
      expect(themeId.current).toBe('neon');

      act(() => actions.current.revertToPreviousTheme());
      expect(themeId.current).toBe('slate');
    });

    it('revertToPreviousTheme clears previousTheme', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: prev } = renderHook(() => usePreviousTheme());

      act(() => actions.current.selectBuiltInTheme('neon'));
      expect(prev.current).not.toBeNull();

      act(() => actions.current.revertToPreviousTheme());
      expect(prev.current).toBeNull();
    });

    it('revertToPreviousTheme is no-op when no previous theme', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: themeId } = renderHook(() => useActiveThemeId());

      // No previous theme set
      act(() => actions.current.revertToPreviousTheme());
      expect(themeId.current).toBe('slate');
    });
  });

  describe('custom profile CRUD', () => {
    it('createProfile adds a new profile', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: profiles } = renderHook(() => useCustomProfiles());

      let profile;
      act(() => {
        profile = actions.current.createProfile('My Theme', 'aurora');
      });
      void profile; // used to verify creation

      expect(profiles.current).toHaveLength(1);
      expect(profiles.current[0].name).toBe('My Theme');
      expect(profiles.current[0].baseThemeId).toBe('aurora');
    });

    it('updateProfile modifies an existing profile', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: profiles } = renderHook(() => useCustomProfiles());

      let profile: ReturnType<typeof actions.current.createProfile>;
      act(() => {
        profile = actions.current.createProfile('Original', 'neon');
      });

      act(() => {
        actions.current.updateProfile(profile.id, { name: 'Updated' });
      });

      expect(profiles.current[0].name).toBe('Updated');
    });

    it('deleteProfile removes a profile', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: profiles } = renderHook(() => useCustomProfiles());

      let profile: ReturnType<typeof actions.current.createProfile>;
      act(() => {
        profile = actions.current.createProfile('To Delete', 'frost');
      });
      expect(profiles.current).toHaveLength(1);

      act(() => {
        actions.current.deleteProfile(profile.id);
      });
      expect(profiles.current).toHaveLength(0);
    });

    it('deleteProfile falls back to the default theme if active profile is deleted', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: themeId } = renderHook(() => useActiveThemeId());

      let profile: ReturnType<typeof actions.current.createProfile>;
      act(() => {
        profile = actions.current.createProfile('Active', 'waves');
        actions.current.selectCustomProfile(profile.id);
      });
      expect(themeId.current).toBe(profile!.id);

      act(() => {
        actions.current.deleteProfile(profile!.id);
      });
      expect(themeId.current).toBe('slate');
    });

    it('cloneBuiltIn creates a profile based on a built-in theme', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: profiles } = renderHook(() => useCustomProfiles());

      act(() => {
        actions.current.cloneBuiltIn('silk', 'Silk Copy');
      });

      expect(profiles.current).toHaveLength(1);
      expect(profiles.current[0].name).toBe('Silk Copy');
      expect(profiles.current[0].baseThemeId).toBe('silk');
    });
  });

  describe('preview', () => {
    it('setPreviewTheme sets preview and isPreviewing', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: preview } = renderHook(() => usePreviewTheme());
      const { result: isPreviewing } = renderHook(() => useIsPreviewing());
      const { result: resolved } = renderHook(() => useResolvedTheme());

      expect(isPreviewing.current).toBe(false);

      act(() => {
        // Use the current resolved theme as a mock preview
        if (resolved.current) {
          actions.current.setPreviewTheme({
            ...resolved.current,
            id: 'preview-test',
          });
        }
      });

      expect(isPreviewing.current).toBe(true);
      expect(preview.current?.id).toBe('preview-test');
    });

    it('clearing preview reverts to committed theme', () => {
      const { result: actions } = renderHook(() => useThemeActions());
      const { result: isPreviewing } = renderHook(() => useIsPreviewing());
      const { result: resolved } = renderHook(() => useResolvedTheme());

      act(() => {
        if (resolved.current) {
          actions.current.setPreviewTheme({
            ...resolved.current,
            id: 'temp',
          });
        }
      });
      expect(isPreviewing.current).toBe(true);

      act(() => {
        actions.current.setPreviewTheme(null);
      });
      expect(isPreviewing.current).toBe(false);
    });
  });
});
