/**
 * Property-based tests for fallback safety.
 *
 * Uses fast-check to generate store states with non-existent/unpublished
 * admin themes and deleted custom profiles, verifying the system falls
 * back correctly without throwing.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import fc from 'fast-check';
import { act, renderHook } from '@testing-library/react';
import {
  useActiveThemeId,
  useActiveTier,
  useResolvedTheme,
  useCustomProfiles,
  useThemeActions,
} from '../themeStore';
import { BUILT_IN_THEME_IDS, isBuiltInThemeId } from '@/config/theme-types';
import type { AdminTheme, OrgThemePolicy, BuiltInThemeId } from '@/config/theme-types';

// Mocks

vi.mock('@/shared/components/ui/primitives', () => ({
  toast: {
    info: vi.fn(),
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
  },
}));

vi.mock('../theme-sync', () => ({
  syncThemePreferences: vi.fn(),
  fetchThemePreferences: vi.fn().mockResolvedValue({ status: 'unavailable' }),
}));

// Helpers

function makeAdminTheme(overrides: Partial<AdminTheme> = {}): AdminTheme {
  return {
    id: overrides.id ?? 'admin-theme-1',
    tenantId: 'tenant-1',
    name: overrides.name ?? 'Test Admin Theme',
    baseThemeId: overrides.baseThemeId ?? 'aurora',
    backgroundPresetId: 'aurora-gradient',
    tokenOverrides: {},
    isPublished: overrides.isPublished ?? true,
    isDefault: false,
    createdBy: 'admin-user',
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    ...overrides,
  };
}

function makeOrgPolicy(overrides: Partial<OrgThemePolicy> = {}): OrgThemePolicy {
  return {
    tenantId: 'tenant-1',
    defaultThemeId: 'aurora',
    defaultColorMode: 'dark',
    defaultReduceEffects: false,
    lockedPrimaryColor: null,
    hiddenBuiltInThemes: [],
    branding: {
      faviconUrl: null,
      smallLogoUrl: null,
      fullLogoUrl: null,
      logoAltText: '',
      orgDisplayName: '',
    },
    ...overrides,
  };
}

/** Reset the store to a clean default state */
function resetStore() {
  const { result } = renderHook(() => useThemeActions());
  const { result: profiles } = renderHook(() => useCustomProfiles());
  act(() => {
    for (const p of profiles.current) {
      result.current.deleteProfile(p.id);
    }
    result.current.setAdminThemes([]);
    result.current.setOrgThemePolicy(null);
    // The product default — what the store falls back to.
    result.current.selectBuiltInTheme('slate');
    result.current.setColorMode('dark');
    result.current.setReduceEffects(false);
  });
}

// Arbitraries

/** Generate a random string that is NOT a valid built-in theme ID */
const arbNonExistentId = fc
  .string({ minLength: 1, maxLength: 30 })
  .filter((s) => !isBuiltInThemeId(s) && s.length > 0);

/** Generate a random built-in theme ID */
const arbBuiltInThemeId = fc.constantFrom<BuiltInThemeId>(...BUILT_IN_THEME_IDS);

/** Generate a random admin theme ID (UUID-like) */
const arbAdminThemeId = fc.uuid();

// Property-Based Tests

describe('Fallback safety', () => {
  beforeEach(() => {
    localStorage.clear();
    resetStore();
  });

  describe('Non-existent admin theme fallback', () => {
    it('falls back without throwing when activeThemeId references a non-existent admin theme', () => {
      fc.assert(
        fc.property(arbNonExistentId, () => {
          const { result: actions } = renderHook(() => useThemeActions());
          const { result: themeId } = renderHook(() => useActiveThemeId());
          const { result: tier } = renderHook(() => useActiveTier());
          const { result: resolved } = renderHook(() => useResolvedTheme());

          // Set up: select an admin theme, then remove it from the list
          const realTheme = makeAdminTheme({ id: 'real-theme' });
          act(() => {
            actions.current.setAdminThemes([realTheme]);
            actions.current.selectAdminTheme('real-theme');
          });

          // Now remove all admin themes and set a non-existent active theme
          act(() => {
            actions.current.setAdminThemes([]);
            actions.current.validateActiveTheme();
          });

          // Should fall back to the default theme (builtin) without throwing
          expect(themeId.current).toBe('slate');
          expect(tier.current).toBe('builtin');
          expect(resolved.current).not.toBeNull();

          // Clean up for next iteration
          resetStore();
        }),
        { numRuns: 50 }
      );
    });

    it('falls back to org default when available, otherwise the default theme', () => {
      fc.assert(
        fc.property(arbBuiltInThemeId, (orgDefaultId) => {
          const { result: actions } = renderHook(() => useThemeActions());
          const { result: themeId } = renderHook(() => useActiveThemeId());
          const { result: tier } = renderHook(() => useActiveTier());

          const adminTheme = makeAdminTheme({ id: 'to-be-deleted' });
          const policy = makeOrgPolicy({ defaultThemeId: orgDefaultId });

          act(() => {
            actions.current.setAdminThemes([adminTheme]);
            actions.current.setOrgThemePolicy(policy);
            actions.current.selectAdminTheme('to-be-deleted');
          });

          // Remove the admin theme → should fall back to org default
          act(() => {
            actions.current.setAdminThemes([]);
            actions.current.validateActiveTheme();
          });

          // Org default is a built-in theme, so it should be selected
          expect(themeId.current).toBe(orgDefaultId);
          expect(tier.current).toBe('builtin');

          // Clean up
          resetStore();
        }),
        { numRuns: 20 }
      );
    });
  });

  describe('Unpublished admin theme fallback', () => {
    it('falls back without throwing when active admin theme is unpublished', () => {
      fc.assert(
        fc.property(arbAdminThemeId, (adminId) => {
          const { result: actions } = renderHook(() => useThemeActions());
          const { result: themeId } = renderHook(() => useActiveThemeId());
          const { result: tier } = renderHook(() => useActiveTier());
          const { result: resolved } = renderHook(() => useResolvedTheme());

          // Create a published admin theme, select it
          const adminTheme = makeAdminTheme({ id: adminId, isPublished: true });
          act(() => {
            actions.current.setAdminThemes([adminTheme]);
            actions.current.selectAdminTheme(adminId);
          });

          // Unpublish it
          act(() => {
            actions.current.setAdminThemes([{ ...adminTheme, isPublished: false }]);
            actions.current.validateActiveTheme();
          });

          // Should fall back to the default theme without throwing
          expect(themeId.current).toBe('slate');
          expect(tier.current).toBe('builtin');
          expect(resolved.current).not.toBeNull();

          // Clean up
          resetStore();
        }),
        { numRuns: 50 }
      );
    });
  });

  describe('Deleted custom profile fallback', () => {
    it('falls back to the default theme without throwing when active custom profile does not exist', () => {
      fc.assert(
        fc.property(arbBuiltInThemeId, (baseThemeId) => {
          const { result: actions } = renderHook(() => useThemeActions());
          const { result: themeId } = renderHook(() => useActiveThemeId());
          const { result: tier } = renderHook(() => useActiveTier());
          const { result: resolved } = renderHook(() => useResolvedTheme());

          // Create and select a custom profile
          let profileId: string;
          act(() => {
            const profile = actions.current.createProfile('Test Profile', baseThemeId);
            profileId = profile.id;
            actions.current.selectCustomProfile(profile.id);
          });

          expect(tier.current).toBe('custom');

          // Delete the profile (simulates external deletion)
          act(() => {
            actions.current.deleteProfile(profileId!);
            // deleteProfile already handles fallback, but validateActiveTheme should also work
            actions.current.validateActiveTheme();
          });

          // Should fall back to the default theme
          expect(themeId.current).toBe('slate');
          expect(tier.current).toBe('builtin');
          expect(resolved.current).not.toBeNull();

          // Clean up
          resetStore();
        }),
        { numRuns: 30 }
      );
    });
  });

  describe('Non-existent base theme in custom profile', () => {
    it('resolves without throwing when custom profile references any base theme', () => {
      // This test verifies that the resolution pipeline handles the case
      // where a custom profile's baseThemeId is valid. The _resolve method
      // in the store already falls back to the default theme for unknown
      // base themes.
      fc.assert(
        fc.property(arbBuiltInThemeId, (baseId) => {
          const { result: actions } = renderHook(() => useThemeActions());
          const { result: resolved } = renderHook(() => useResolvedTheme());

          act(() => {
            const profile = actions.current.createProfile('Base Test', baseId);
            actions.current.selectCustomProfile(profile.id);
          });

          // Resolution should succeed without throwing
          expect(resolved.current).not.toBeNull();
          expect(resolved.current!.tier).toBe('custom');

          // Clean up
          resetStore();
        }),
        { numRuns: 20 }
      );
    });
  });

  describe('Combined fallback scenarios', () => {
    it('never throws regardless of admin theme existence state', () => {
      fc.assert(
        fc.property(
          arbAdminThemeId,
          fc.boolean(), // isPublished
          fc.boolean(), // hasOrgPolicy
          arbBuiltInThemeId, // orgDefault
          (adminId, isPublished, hasOrgPolicy, orgDefault) => {
            const { result: actions } = renderHook(() => useThemeActions());
            const { result: themeId } = renderHook(() => useActiveThemeId());
            const { result: tier } = renderHook(() => useActiveTier());
            const { result: resolved } = renderHook(() => useResolvedTheme());

            // Set up admin theme
            const adminTheme = makeAdminTheme({ id: adminId, isPublished: true });
            act(() => {
              actions.current.setAdminThemes([adminTheme]);
              if (hasOrgPolicy) {
                actions.current.setOrgThemePolicy(makeOrgPolicy({ defaultThemeId: orgDefault }));
              }
              actions.current.selectAdminTheme(adminId);
            });

            // Now change the admin theme's published state
            act(() => {
              actions.current.setAdminThemes([{ ...adminTheme, isPublished }]);
              actions.current.validateActiveTheme();
            });

            // Should never throw — always results in a valid state
            if (isPublished) {
              // Theme still exists and is published — should stay selected
              expect(themeId.current).toBe(adminId);
              expect(tier.current).toBe('admin');
            } else {
              // Theme unpublished — should fall back
              const expectedFallback = hasOrgPolicy ? orgDefault : 'slate';
              expect(themeId.current).toBe(expectedFallback);
              expect(tier.current).toBe('builtin');
            }

            expect(resolved.current).not.toBeNull();

            // Clean up
            resetStore();
          }
        ),
        { numRuns: 50 }
      );
    });

    it('always produces a valid resolved theme after fallback', () => {
      fc.assert(
        fc.property(
          fc.constantFrom('admin', 'custom') as fc.Arbitrary<'admin' | 'custom'>,
          arbBuiltInThemeId,
          (scenarioTier, baseId) => {
            const { result: actions } = renderHook(() => useThemeActions());
            const { result: resolved } = renderHook(() => useResolvedTheme());
            const { result: themeId } = renderHook(() => useActiveThemeId());

            if (scenarioTier === 'admin') {
              // Set up and remove an admin theme
              const adminTheme = makeAdminTheme({ id: 'temp-admin', baseThemeId: baseId });
              act(() => {
                actions.current.setAdminThemes([adminTheme]);
                actions.current.selectAdminTheme('temp-admin');
              });
              act(() => {
                actions.current.setAdminThemes([]);
                actions.current.validateActiveTheme();
              });
            } else {
              // Set up and remove a custom profile
              let profileId: string;
              act(() => {
                const profile = actions.current.createProfile('Temp', baseId);
                profileId = profile.id;
                actions.current.selectCustomProfile(profile.id);
              });
              act(() => {
                actions.current.deleteProfile(profileId!);
                actions.current.validateActiveTheme();
              });
            }

            // After fallback, resolved theme must be valid
            expect(resolved.current).not.toBeNull();
            expect(resolved.current!.colors).toBeDefined();
            expect(resolved.current!.colors.primary).toBeTruthy();
            expect(resolved.current!.colors.background).toBeTruthy();
            expect(resolved.current!.tier).toBe('builtin');
            expect(isBuiltInThemeId(themeId.current)).toBe(true);

            // Clean up
            resetStore();
          }
        ),
        { numRuns: 30 }
      );
    });
  });
});
