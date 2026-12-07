/**
 * Theme Zustand store — manages all theme state.
 *
 * Exports atomic selector hooks and a single useThemeActions() hook.
 * The internal store is NEVER exported directly.
 */

import { create } from 'zustand';
import { subscribeWithSelector, persist } from 'zustand/middleware';
import { logger } from '@/utils/logger';
import { themes } from '@/config/themes';
import type {
  ThemeId,
  ThemeTier,
  ColorMode,
  BuiltInThemeId,
  CustomThemeProfile,
  AdminTheme,
  OrgThemePolicy,
  ResolvedTheme,
  PreviousThemeState,
} from '@/config/theme-types';
import { isBuiltInThemeId, BUILT_IN_THEME_IDS } from '@/config/theme-types';
import { resolveTheme } from '@/config/theme-resolver';
import type { ThemeConfig } from '@/config/themes';
import type { BuiltInTheme, UserThemePreference } from '@/config/theme-types';
import { syncThemePreferences, fetchThemePreferences } from './theme-sync';
import { isUnsynced } from '@/shared/utils/unsyncedPreference';
import { toast } from '@/shared/components/ui/primitives';

// Adapter: convert existing ThemeConfig to BuiltInTheme shape

function adaptThemeConfig(config: ThemeConfig): BuiltInTheme {
  return {
    tier: 'builtin',
    id: config.name as BuiltInThemeId,
    displayName: config.displayName,
    description: config.description,
    typography: {
      id: config.name,
      // Hyphenated theme ids (tokyo-night) map to SCREAMING_SNAKE_CASE
      // locale keys (THEMES.TOKYO_NIGHT) per the i18n naming convention.
      name: `THEMES.${config.name.toUpperCase().replace(/-/g, '_')}`,
      ...config.typography,
    },
    defaultColorSchema: 'default',
    // Newer themes author their own preset id; the original seven follow the
    // `${name}-gradient` naming convention (aurora-gradient, neon-city, ...).
    defaultBackground: config.defaultBackground ?? `${config.name}-gradient`,
    ...(config.surfaceStyle ? { surfaceStyle: config.surfaceStyle } : {}),
    // Curated themes author their experience; community recreations get
    // neutral defaults derived from their surface identity.
    experience: config.experience ?? {
      density: 'balanced',
      surfaceStyle: config.surfaceStyle ?? 'glass',
      chromeGlassLevel: config.surfaceStyle === 'solid' ? 'none' : 'medium',
      shadowProfile: 'soft',
      motionProfile: 'default',
      typographyMood: 'neutral',
    },
    colors: config.colors,
    glass: {
      light: {
        ...config.glass.light,
        saturate: config.glass.light.saturate ?? '180%',
        elevatedSaturate: config.glass.light.elevatedSaturate ?? '200%',
        innerShadow: config.glass.light.innerShadow ?? 'inset 0 1px 0 rgba(255, 255, 255, 0.08)',
        noiseOpacity: config.glass.light.noiseOpacity ?? 0.03,
      },
      dark: {
        ...config.glass.dark,
        saturate: config.glass.dark.saturate ?? '180%',
        elevatedSaturate: config.glass.dark.elevatedSaturate ?? '200%',
        innerShadow: config.glass.dark.innerShadow ?? 'inset 0 1px 0 rgba(255, 255, 255, 0.05)',
        noiseOpacity: config.glass.dark.noiseOpacity ?? 0.03,
      },
    },
    solid: config.solid,
    card: config.card,
    entity: config.entity,
    panel: config.panel,
    dataTable: config.dataTable,
    effects: config.effects,
  };
}

/** All built-in themes adapted to BuiltInTheme shape */
const builtInThemes: Record<BuiltInThemeId, BuiltInTheme> = Object.fromEntries(
  BUILT_IN_THEME_IDS.map((id) => [id, adaptThemeConfig(themes[id])])
) as Record<BuiltInThemeId, BuiltInTheme>;

// Default theme

/**
 * The product default built-in theme: applied to a fresh session and used as
 * the last-resort fallback whenever the selected theme becomes unavailable
 * (unknown id, hidden by org policy, deleted admin theme / custom profile).
 *
 * Slate is the authored default — a calm, monochrome-first hybrid-surface
 * theme, a quieter first impression than the vivid glass flagships.
 */
const DEFAULT_THEME_ID = 'slate' satisfies BuiltInThemeId;

/** Display name of {@link DEFAULT_THEME_ID}, used in fallback toasts. */
const DEFAULT_THEME_NAME = builtInThemes[DEFAULT_THEME_ID].displayName;

/** The theme that was the default before {@link DEFAULT_THEME_ID} took over. */
const PREVIOUS_DEFAULT_THEME_ID = 'aurora' satisfies BuiltInThemeId;

// Fallback toast helper

/**
 * Returns a fallback toast message. Uses a static English string because
 * the store runs outside React and cannot use i18n hooks directly.
 * The message matches the `settings:THEME_TOAST.FALLBACK` i18n key.
 */
function getFallbackMessage(themeName: string): string {
  return `Your theme is no longer available. Switched to ${themeName}.`;
}

// Store types

interface ThemeActions {
  // Selection
  selectBuiltInTheme: (id: BuiltInThemeId) => void;
  selectCustomProfile: (id: string) => void;
  selectAdminTheme: (id: string) => void;

  // Undo
  revertToPreviousTheme: () => void;

  // Mode toggles
  setColorMode: (mode: ColorMode) => void;
  toggleColorMode: () => void;
  /** Accessibility/performance: flatter surfaces, less blur, no glow. */
  setReduceEffects: (value: boolean) => void;

  // Live preview
  setPreviewTheme: (resolved: ResolvedTheme | null) => void;

  // Custom profile CRUD
  createProfile: (name: string, baseThemeId: BuiltInThemeId) => CustomThemeProfile;
  updateProfile: (id: string, updates: Partial<CustomThemeProfile>) => void;
  deleteProfile: (id: string) => void;
  cloneBuiltIn: (baseId: BuiltInThemeId, name: string) => CustomThemeProfile;

  // Admin theme management (stubs — backend integration in E-003)
  setAdminThemes: (themes: AdminTheme[]) => void;
  setOrgThemePolicy: (policy: OrgThemePolicy | null) => void;

  // Backend sync
  syncToBackend: () => void;
  loadFromBackend: () => Promise<void>;

  // Fallback safety
  validateActiveTheme: () => void;

  // Resolution (internal)
  _resolve: () => void;
}

interface ThemeState {
  activeThemeId: ThemeId;
  activeTier: ThemeTier;
  colorMode: ColorMode;
  reduceEffects: boolean;
  updatedAt: string;
  resolved: ResolvedTheme | null;
  previewTheme: ResolvedTheme | null;
  previousTheme: PreviousThemeState | null;
  customProfiles: CustomThemeProfile[];
  adminThemes: AdminTheme[];
  orgThemePolicy: OrgThemePolicy | null;
  actions: ThemeActions;
}

/** The slice of store state written to localStorage — mirrors `partialize`. */
type ThemePersistedState = Pick<
  ThemeState,
  'activeThemeId' | 'activeTier' | 'colorMode' | 'reduceEffects' | 'updatedAt' | 'customProfiles'
>;

// Store creation

const useThemeStoreInternal = create<ThemeState>()(
  subscribeWithSelector(
    persist(
      (set, get) => ({
        activeThemeId: DEFAULT_THEME_ID,
        activeTier: 'builtin' as ThemeTier,
        colorMode: 'dark',
        reduceEffects: false,
        updatedAt: new Date().toISOString(),
        resolved: null,
        previewTheme: null,
        previousTheme: null,
        customProfiles: [],
        adminThemes: [],
        orgThemePolicy: null,

        actions: {
          selectBuiltInTheme: (id) => {
            const state = get();
            set({
              previousTheme: {
                themeId: state.activeThemeId,
                tier: state.activeTier,
                colorMode: state.colorMode,
                reduceEffects: state.reduceEffects,
              },
              activeThemeId: id,
              activeTier: 'builtin',
              updatedAt: new Date().toISOString(),
            });
            get().actions._resolve();
            get().actions.syncToBackend();
          },

          selectCustomProfile: (id) => {
            const state = get();
            const profile = state.customProfiles.find((p) => p.id === id);
            if (!profile) return;
            set({
              previousTheme: {
                themeId: state.activeThemeId,
                tier: state.activeTier,
                colorMode: state.colorMode,
                reduceEffects: state.reduceEffects,
              },
              activeThemeId: id,
              activeTier: 'custom',
              colorMode: profile.colorMode,
              updatedAt: new Date().toISOString(),
            });
            get().actions._resolve();
            get().actions.syncToBackend();
          },

          selectAdminTheme: (id) => {
            const state = get();
            set({
              previousTheme: {
                themeId: state.activeThemeId,
                tier: state.activeTier,
                colorMode: state.colorMode,
                reduceEffects: state.reduceEffects,
              },
              activeThemeId: id,
              activeTier: 'admin',
              updatedAt: new Date().toISOString(),
            });
            get().actions._resolve();
            get().actions.syncToBackend();
          },

          revertToPreviousTheme: () => {
            const prev = get().previousTheme;
            if (!prev) return;
            set({
              activeThemeId: prev.themeId,
              activeTier: prev.tier,
              colorMode: prev.colorMode,
              reduceEffects: prev.reduceEffects,
              previousTheme: null,
            });
            get().actions._resolve();
          },

          setColorMode: (mode) => {
            set({ colorMode: mode, updatedAt: new Date().toISOString() });
            get().actions._resolve();
            get().actions.syncToBackend();
          },

          toggleColorMode: () => {
            const current = get().colorMode;
            set({
              colorMode: current === 'dark' ? 'light' : 'dark',
              updatedAt: new Date().toISOString(),
            });
            get().actions._resolve();
            get().actions.syncToBackend();
          },

          setReduceEffects: (value) => {
            set({ reduceEffects: value, updatedAt: new Date().toISOString() });
            get().actions._resolve();
            get().actions.syncToBackend();
          },

          setPreviewTheme: (resolved) => {
            set({ previewTheme: resolved });
          },

          createProfile: (name, baseThemeId) => {
            const now = new Date().toISOString();
            const state = get();
            const profile: CustomThemeProfile = {
              id: crypto.randomUUID(),
              name,
              baseThemeId,
              backgroundPresetId:
                builtInThemes[baseThemeId]?.defaultBackground ??
                builtInThemes[DEFAULT_THEME_ID].defaultBackground,
              colorMode: state.colorMode,
              tokenOverrides: {},
              isFavorite: false,
              lastUsedAt: now,
              createdAt: now,
              updatedAt: now,
            };
            set({ customProfiles: [...state.customProfiles, profile] });
            return profile;
          },

          updateProfile: (id, updates) => {
            set({
              customProfiles: get().customProfiles.map((p) =>
                p.id === id ? { ...p, ...updates, updatedAt: new Date().toISOString() } : p
              ),
            });
          },

          deleteProfile: (id) => {
            const state = get();
            set({
              customProfiles: state.customProfiles.filter((p) => p.id !== id),
            });
            // If deleted profile was active, fall back to the default theme
            if (state.activeThemeId === id) {
              set({ activeThemeId: DEFAULT_THEME_ID, activeTier: 'builtin' });
              get().actions._resolve();
            }
          },

          cloneBuiltIn: (baseId, name) => {
            return get().actions.createProfile(name, baseId);
          },

          setAdminThemes: (adminThemes) => {
            // Unknown override keys are inert at resolution time
            // (applyTokenOverrides logs and skips them) — no boundary
            // normalization needed.
            set({ adminThemes });
          },

          setOrgThemePolicy: (policy) => {
            set({ orgThemePolicy: policy });
          },

          syncToBackend: () => {
            const { activeThemeId, activeTier, colorMode, reduceEffects } = get();
            const prefs: UserThemePreference = {
              activeThemeId,
              activeTier,
              colorMode,
              reduceEffects,
              updatedAt: new Date().toISOString(),
            };
            // Fire-and-forget — localStorage is authoritative
            syncThemePreferences(prefs);
          },

          loadFromBackend: async () => {
            // Signed in: the backend is the source of truth, and this store's
            // localStorage copy (what the login page and first paint use) is updated
            // from it. Two exceptions keep a local choice from being lost: a change
            // the backend never confirmed is pushed rather than overwritten, and a
            // user who never saved a theme has their local choice uploaded instead
            // of being reset to the defaults the backend would answer with.
            if (isUnsynced('appearance')) {
              logger.debug('[ThemeStore] Unsynced local theme; pushing it to the backend');
              get().actions.syncToBackend();
              return;
            }

            const remote = await fetchThemePreferences();
            if (remote.status === 'unavailable') return;
            if (remote.status === 'unsaved') {
              get().actions.syncToBackend();
              return;
            }

            const { activeThemeId: resolvedId, colorMode, reduceEffects } = remote.prefs;

            // Restore the theme tier: use the synced tier when present;
            // records without a tier derive it from the id shape —
            // built-in ids are known statically, locally-known profile ids
            // are custom, and anything else must be an admin theme.
            const derivedTier: ThemeTier = isBuiltInThemeId(resolvedId)
              ? 'builtin'
              : get().customProfiles.some((p) => p.id === resolvedId)
                ? 'custom'
                : 'admin';
            const activeTier: ThemeTier = remote.prefs.activeTier ?? derivedTier;

            set({
              activeThemeId: resolvedId,
              activeTier,
              colorMode,
              reduceEffects,
              updatedAt: new Date().toISOString(),
            });
            get().actions._resolve();
            logger.info('[ThemeStore] Applied preferences from backend', {
              activeThemeId: resolvedId,
              activeTier,
            });
          },

          validateActiveTheme: () => {
            const state = get();
            const { activeThemeId, activeTier, adminThemes, orgThemePolicy, customProfiles } =
              state;

            // --- Handle unknown built-in id (e.g. a selection persisted
            // before a theme was removed from the curated set) ---
            if (activeTier === 'builtin' && !isBuiltInThemeId(activeThemeId)) {
              set({
                activeThemeId: DEFAULT_THEME_ID,
                activeTier: 'builtin',
                updatedAt: new Date().toISOString(),
              });
              get().actions._resolve();
              toast.info(getFallbackMessage(DEFAULT_THEME_NAME));
              logger.info('[ThemeStore] Unknown built-in theme fallback applied', {
                from: activeThemeId,
                to: DEFAULT_THEME_ID,
              });
              return;
            }

            // --- Handle built-in theme hidden by org policy ---
            const hidden = orgThemePolicy?.hiddenBuiltInThemes ?? [];
            if (activeTier === 'builtin' && hidden.includes(activeThemeId as BuiltInThemeId)) {
              // Prefer the org default when it is a visible built-in or a
              // published admin theme; the product default is the last resort
              // (used even when the policy hides it — some theme must render).
              const orgDefault = orgThemePolicy?.defaultThemeId;
              let fallbackId: ThemeId = DEFAULT_THEME_ID;
              let fallbackTier: ThemeTier = 'builtin';
              if (orgDefault && isBuiltInThemeId(orgDefault) && !hidden.includes(orgDefault)) {
                fallbackId = orgDefault;
              } else if (
                orgDefault &&
                !isBuiltInThemeId(orgDefault) &&
                adminThemes.some((t) => t.id === orgDefault && t.isPublished)
              ) {
                fallbackId = orgDefault;
                fallbackTier = 'admin';
              }

              // No policy-compliant alternative (e.g. the default theme itself
              // hidden with no valid org default) — keep the current theme
              // rather than looping on an equally-hidden fallback.
              if (fallbackId !== activeThemeId) {
                const fallbackName =
                  fallbackTier === 'builtin'
                    ? (builtInThemes[fallbackId as BuiltInThemeId]?.displayName ??
                      DEFAULT_THEME_NAME)
                    : (adminThemes.find((t) => t.id === fallbackId)?.name ?? DEFAULT_THEME_NAME);

                set({
                  activeThemeId: fallbackId,
                  activeTier: fallbackTier,
                  updatedAt: new Date().toISOString(),
                });
                get().actions._resolve();
                toast.info(getFallbackMessage(fallbackName));
                logger.info('[ThemeStore] Hidden built-in theme fallback applied', {
                  from: activeThemeId,
                  to: fallbackId,
                });
                return;
              }
            }

            try {
              const raw = localStorage.getItem('mlake-theme-store');
              if (raw !== null) {
                const parsed = JSON.parse(raw);
                // Check for incompatible schema — state must be an object with activeThemeId
                if (
                  typeof parsed !== 'object' ||
                  parsed === null ||
                  (parsed.state && typeof parsed.state.activeThemeId !== 'string')
                ) {
                  throw new Error('Incompatible schema');
                }
              }
            } catch {
              logger.warn(
                '[ThemeStore] Corrupted localStorage detected, clearing and applying defaults'
              );
              localStorage.removeItem('mlake-theme-store');
              set({
                activeThemeId: DEFAULT_THEME_ID,
                activeTier: 'builtin',
                colorMode: 'dark',
                reduceEffects: false,
                updatedAt: new Date().toISOString(),
              });
              get().actions._resolve();
              toast.info(getFallbackMessage(DEFAULT_THEME_NAME));
              return;
            }

            if (activeTier === 'admin') {
              const themeExists = adminThemes.some((t) => t.id === activeThemeId && t.isPublished);
              if (!themeExists) {
                const fallbackId: ThemeId = orgThemePolicy?.defaultThemeId ?? DEFAULT_THEME_ID;
                const fallbackTier: ThemeTier = isBuiltInThemeId(fallbackId) ? 'builtin' : 'admin';

                // Verify the org default actually exists if it's an admin theme
                let resolvedFallbackId = fallbackId;
                let resolvedFallbackTier = fallbackTier;
                if (fallbackTier === 'admin') {
                  const orgDefaultExists = adminThemes.some(
                    (t) => t.id === fallbackId && t.isPublished
                  );
                  if (!orgDefaultExists) {
                    resolvedFallbackId = DEFAULT_THEME_ID;
                    resolvedFallbackTier = 'builtin';
                  }
                }

                const fallbackName =
                  resolvedFallbackTier === 'builtin'
                    ? (builtInThemes[resolvedFallbackId as BuiltInThemeId]?.displayName ??
                      DEFAULT_THEME_NAME)
                    : (adminThemes.find((t) => t.id === resolvedFallbackId)?.name ??
                      DEFAULT_THEME_NAME);

                set({
                  activeThemeId: resolvedFallbackId,
                  activeTier: resolvedFallbackTier,
                  updatedAt: new Date().toISOString(),
                });
                get().actions._resolve();
                toast.info(getFallbackMessage(fallbackName));
                logger.info('[ThemeStore] Admin theme fallback applied', {
                  from: activeThemeId,
                  to: resolvedFallbackId,
                });
                return;
              }
            }

            if (activeTier === 'custom') {
              const profileExists = customProfiles.some((p) => p.id === activeThemeId);
              if (!profileExists) {
                set({
                  activeThemeId: DEFAULT_THEME_ID,
                  activeTier: 'builtin',
                  updatedAt: new Date().toISOString(),
                });
                get().actions._resolve();
                toast.info(getFallbackMessage(DEFAULT_THEME_NAME));
                logger.info('[ThemeStore] Custom profile fallback applied', {
                  from: activeThemeId,
                  to: DEFAULT_THEME_ID,
                });
                return;
              }

              // --- Handle custom profile referencing non-existent base theme ---
              const profile = customProfiles.find((p) => p.id === activeThemeId);
              if (profile && !builtInThemes[profile.baseThemeId]) {
                logger.warn(
                  '[ThemeStore] Custom profile references non-existent base theme, using the default theme',
                  {
                    profileId: profile.id,
                    baseThemeId: profile.baseThemeId,
                    defaultThemeId: DEFAULT_THEME_ID,
                  }
                );
                // The resolution pipeline already handles this in _resolve by
                // falling back to the default theme, but we re-resolve to
                // ensure consistency
                get().actions._resolve();
              }
            }
          },

          _resolve: () => {
            const state = get();
            const { activeThemeId, activeTier, colorMode, reduceEffects } = state;

            let resolved: ResolvedTheme;

            if (activeTier === 'builtin' && isBuiltInThemeId(activeThemeId)) {
              resolved = resolveTheme(
                { tier: 'builtin', theme: builtInThemes[activeThemeId] },
                colorMode,
                reduceEffects
              );
            } else if (activeTier === 'custom') {
              const profile = state.customProfiles.find((p) => p.id === activeThemeId);
              if (profile) {
                resolved = resolveTheme(
                  { tier: 'custom', profile, builtInThemes },
                  colorMode,
                  reduceEffects
                );
              } else {
                // Fallback
                resolved = resolveTheme(
                  { tier: 'builtin', theme: builtInThemes[DEFAULT_THEME_ID] },
                  colorMode,
                  reduceEffects
                );
              }
            } else if (activeTier === 'admin') {
              const adminTheme = state.adminThemes.find((t) => t.id === activeThemeId);
              if (adminTheme) {
                resolved = resolveTheme(
                  { tier: 'admin', adminTheme, builtInThemes },
                  colorMode,
                  reduceEffects
                );
              } else {
                resolved = resolveTheme(
                  { tier: 'builtin', theme: builtInThemes[DEFAULT_THEME_ID] },
                  colorMode,
                  reduceEffects
                );
              }
            } else {
              // Unknown tier — fallback
              resolved = resolveTheme(
                { tier: 'builtin', theme: builtInThemes[DEFAULT_THEME_ID] },
                colorMode,
                reduceEffects
              );
            }

            set({ resolved });
          },
        },
      }),
      {
        name: 'mlake-theme-store',
        // Historical migrations (v2 presets→tokenOverrides, v3 visualMode→
        // reduceEffects, v4 retired-theme remap) were removed after the
        // architecture redeploy: persisted state from older versions is
        // discarded by zustand and the store falls back to defaults, with
        // validateActiveTheme as the runtime safety net.
        //
        // v5: the product default moved aurora → slate. Sessions still sitting
        // on the *old* default are moved to the new one; every other
        // selection (an explicitly picked built-in, an admin theme, a custom
        // profile) and all custom profiles are preserved untouched.
        version: 5,
        migrate: (persistedState, version) => {
          const state = persistedState as ThemePersistedState;

          if (
            version < 5 &&
            state !== null &&
            typeof state === 'object' &&
            state.activeTier === 'builtin' &&
            state.activeThemeId === PREVIOUS_DEFAULT_THEME_ID
          ) {
            logger.info('[ThemeStore] Migrating retired default theme to the new default', {
              from: PREVIOUS_DEFAULT_THEME_ID,
              to: DEFAULT_THEME_ID,
            });
            return { ...state, activeThemeId: DEFAULT_THEME_ID };
          }

          return state;
        },
        partialize: (state): ThemePersistedState => ({
          activeThemeId: state.activeThemeId,
          activeTier: state.activeTier,
          colorMode: state.colorMode,
          reduceEffects: state.reduceEffects,
          updatedAt: state.updatedAt,
          customProfiles: state.customProfiles,
        }),
      }
    )
  )
);

// Run initial resolution
useThemeStoreInternal.getState().actions._resolve();

// Exported atomic selector hooks

export const useActiveThemeId = () => useThemeStoreInternal((s) => s.activeThemeId);
export const useActiveTier = () => useThemeStoreInternal((s) => s.activeTier);
export const useColorMode = () => useThemeStoreInternal((s) => s.colorMode);
/** The user's Reduce-effects accessibility/performance setting. */
export const useReduceEffects = () => useThemeStoreInternal((s) => s.reduceEffects);
export const useResolvedTheme = () => useThemeStoreInternal((s) => s.resolved);
export const usePreviewTheme = () => useThemeStoreInternal((s) => s.previewTheme);
export const useEffectiveTheme = () => useThemeStoreInternal((s) => s.previewTheme ?? s.resolved);
export const useCustomProfiles = () => useThemeStoreInternal((s) => s.customProfiles);
export const useAdminThemes = () => useThemeStoreInternal((s) => s.adminThemes);
export const useOrgThemePolicy = () => useThemeStoreInternal((s) => s.orgThemePolicy);
export const usePreviousTheme = () => useThemeStoreInternal((s) => s.previousTheme);
/**
 * Whether the RESOLVED theme renders the glass surface tier — derived from
 * the effective theme (solid-first themes and reduced-effects sessions are
 * never glass). Not a user preference.
 */
export const useIsGlass = () =>
  useThemeStoreInternal((s) => (s.previewTheme ?? s.resolved)?.visualMode === 'glass');
export const useIsPreviewing = () => useThemeStoreInternal((s) => s.previewTheme !== null);
export const useThemeActions = () => useThemeStoreInternal((s) => s.actions);

/** Access to adapted built-in theme definitions */
export { builtInThemes };
