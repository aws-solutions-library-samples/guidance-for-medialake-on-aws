/**
 * Theme system type definitions.
 *
 * Three-tier theme ownership model:
 * 1. Built-in themes — immutable presets (see BUILT_IN_THEME_IDS)
 * 2. Custom profiles — user-created clones with curated preset choices
 * 3. Admin themes — org-wide themes with full customization authority
 *
 * All tiers resolve through the same pipeline to produce a `ResolvedTheme`
 * that maps 1:1 to CSS variables.
 */

// Theme Identity

/** Discriminated union tag for theme ownership */
export type ThemeTier = 'builtin' | 'custom' | 'admin';

/** The curated shipped theme identifiers */
export type BuiltInThemeId =
  | 'classic'
  | 'slate'
  | 'mist'
  | 'aurora'
  | 'frost'
  | 'obsidian'
  | 'neon'
  | 'waves'
  | 'silk'
  | 'brutalist'
  | 'catppuccin'
  | 'tokyo-night'
  | 'dracula'
  | 'nord';

/** Unique ID for custom/admin themes — nanoid */
export type CustomThemeId = string;

/** Union of all possible theme identifiers */
export type ThemeId = BuiltInThemeId | CustomThemeId;

/** Color mode axis */
export type ColorMode = 'light' | 'dark';

/** INTERNAL resolved surface tier — not a user preference. */
export type VisualMode = 'glass' | 'solid';

// Theme Experience Attributes

/** Spacing/urgency posture of the theme. */
export type ThemeDensity = 'compact' | 'balanced' | 'spacious';
/** Authored surface identity — hybrids use restrained glass on chrome only. */
export type SurfaceStyleAttr = 'solid' | 'glass' | 'hybrid';
/** How much glass the app chrome (nav, panels) carries. */
export type ChromeGlassLevel = 'none' | 'subtle' | 'medium' | 'strong';
/** Elevation language of the theme. */
export type ShadowProfile = 'flat' | 'soft' | 'deep';
/** Motion appetite — decorative animation intensity. */
export type MotionProfile = 'minimal' | 'default' | 'expressive';
/** Typographic voice. */
export type TypographyMood = 'neutral' | 'analytic' | 'bold';

/**
 * Experience attributes — how a theme should FEEL beyond its palette.
 * Exposed on the resolved theme and mirrored as `data-*` attributes on the
 * document root so components (cards, chrome, tables, dialogs, nav) can
 * progressively adopt per-theme behavior.
 */
export interface ThemeExperience {
  readonly density: ThemeDensity;
  readonly surfaceStyle: SurfaceStyleAttr;
  readonly chromeGlassLevel: ChromeGlassLevel;
  readonly shadowProfile: ShadowProfile;
  readonly motionProfile: MotionProfile;
  readonly typographyMood: TypographyMood;
}

// Preset Types

export interface ColorSchemaPreset {
  readonly id: string;
  readonly name: string; // i18n key
  readonly description: string; // i18n key
  readonly colors: {
    readonly primary: string;
    readonly secondary: string;
    readonly accent: string;
  };
  /** Preview swatch — the 3 colors rendered as a mini palette */
  readonly swatch: readonly [string, string, string];
}

export interface AccentPairPreset {
  readonly id: string;
  readonly name: string; // i18n key
  readonly primary: string; // hex — the dominant accent
  readonly complement: string; // hex — the complementary accent
}

export type BackgroundType = 'animated' | 'gradient' | 'solid' | 'custom';

export interface BackgroundPreset {
  readonly id: string;
  readonly name: string; // i18n key
  readonly type: BackgroundType;
  /**
   * For 'animated': component key matching lazy-loaded background components
   * For 'gradient': CSS gradient string
   * For 'solid': auto-derived from color schema
   * For 'custom': URL to uploaded asset (admin only)
   */
  readonly value: string;
  /** Thumbnail URL for the gallery picker */
  readonly thumbnail: string;
  /** Which visual modes this background supports */
  readonly supportedModes: readonly VisualMode[];
  /** Admin-only flag — custom uploads */
  readonly adminOnly?: boolean;
}

export interface TypographyPreset {
  readonly id: string;
  readonly name: string; // i18n key
  readonly displayFont: string; // CSS font-family
  readonly bodyFont: string; // CSS font-family
  readonly headingWeight: number;
  readonly bodyWeight: number;
  readonly headingTracking: string; // letter-spacing
  readonly bodyTracking: string;
}

// Token Group Interfaces

export interface SemanticColors {
  readonly primary: string;
  readonly secondary: string;
  readonly accent: string;
  readonly background: string;
  readonly surface: string;
  readonly border: string;
  readonly text: string;
  readonly textSecondary: string;
}

export interface GlassConfig {
  readonly background: string; // rgba
  readonly border: string; // rgba
  readonly opacity: number;
  readonly hoverBackground: string;
  readonly hoverBorder: string;
  readonly shadow: string;
  readonly saturate: string; // e.g. '180%'
  readonly elevatedSaturate: string;
  readonly innerShadow: string;
  readonly noiseOpacity: number;
}

export interface SolidConfig {
  readonly background: string; // hex (opaque)
  readonly border: string;
  readonly hoverBackground: string;
  readonly hoverBorder: string;
  readonly shadow: string;
}

export interface CardTokens {
  readonly background: string;
  readonly border: string;
  readonly hoverBackground: string;
  readonly hoverBorder: string;
  readonly footerBackground: string;
  readonly footerBorder: string;
  readonly mediaBackground: string;
  readonly mediaPlaceholder: string;
  readonly mediaIcon: string;
  readonly badgeBackground: string;
  readonly badgeText: string;
  readonly selectedRing: string;
}

export interface EntityGradientTokens {
  readonly personGradientFrom: string;
  readonly personGradientTo: string;
  readonly orgGradientFrom: string;
  readonly orgGradientTo: string;
  readonly locationGradientFrom: string;
  readonly locationGradientTo: string;
  readonly interviewGradientFrom: string;
  readonly interviewGradientTo: string;
  readonly defaultGradientFrom: string;
  readonly defaultGradientTo: string;
}

export interface PanelTokens {
  readonly background: string;
  readonly border: string;
  readonly headerBackground: string;
  readonly headerBorder: string;
  readonly sectionBackground: string;
  readonly sectionBorder: string;
  readonly inputBackground: string;
  readonly inputBorder: string;
}

export interface DataTableTokens {
  readonly rowSelectedBg: string;
  readonly rowSelectedHoverBg: string;
  readonly rowHoverBg: string;
  readonly headerBg: string;
  readonly groupBg: string;
  readonly groupHoverBg: string;
  readonly groupExpandedBg: string;
  readonly sortColor: string;
  readonly focusRing: string;
  readonly focusRingOffset: string;
  readonly resizeHandle: string;
  readonly resizeHandleActive: string;
  readonly borderSubtle: string;
  readonly borderMedium: string;
  readonly textPrimary: string;
  readonly textSecondary: string;
  readonly textMuted: string;
  readonly statusSuccessBg: string;
  readonly statusSuccessText: string;
  readonly statusWarningBg: string;
  readonly statusWarningText: string;
  readonly statusErrorBg: string;
  readonly statusErrorText: string;
  readonly statusInfoBg: string;
  readonly statusInfoText: string;
  readonly statusNeutralBg: string;
  readonly statusNeutralText: string;
}

export interface EffectTokens {
  readonly blur: string;
  readonly shadow: string;
  readonly glow: string;
}

// Built-In Theme Definition

/**
 * A built-in theme definition. Structurally compatible with the existing
 * ThemeConfig from themes.ts but adds tier discriminant and preset defaults.
 */
export interface BuiltInTheme {
  readonly tier: 'builtin';
  readonly id: BuiltInThemeId;
  readonly displayName: string; // i18n key
  readonly description: string; // i18n key
  readonly typography: TypographyPreset;
  readonly defaultColorSchema: string; // ColorSchemaPreset.id
  readonly defaultBackground: string; // BackgroundPreset.id
  /**
   * Authored surface identity. `'solid'` marks a solid-first theme
   * (classic, brutalist): resolution always uses the opaque solid surface
   * tier. `'hybrid'` themes (frost, obsidian, neon) resolve the glass tier
   * but author restrained values — glass on chrome, steadier content.
   * Omitted/`'glass'` resolves the glass tier at full effects.
   */
  readonly surfaceStyle?: SurfaceStyleAttr;
  /**
   * Semantic marker-colour tokens for timeline marker bars.
   *
   * Partial at every level (mode, token, and a token's `base`/`hues`), because
   * every persisted theme predates this field and every theme persisted before a
   * future token is added will lack that token. Gaps are filled per token from
   * the built-ins by `resolveMarkerPalette`, so a theme that customises only
   * `people` keeps the built-in `compliance` ramp.
   *
   * Replaced the `lanePalette` slot-palette selector: a slot index encodes
   * nothing an author can reason about, and a fixed slot count cannot absorb a
   * kind of lane the server introduces.
   */
  readonly markerPalette?: import('./marker-tokens').MarkerPaletteOverride;
  /** Experience attributes — filled with defaults by the store adapter. */
  readonly experience: ThemeExperience;
  readonly colors: {
    readonly light: SemanticColors;
    readonly dark: SemanticColors;
  };
  readonly glass: {
    readonly light: GlassConfig;
    readonly dark: GlassConfig;
  };
  readonly solid: {
    readonly light: SolidConfig;
    readonly dark: SolidConfig;
  };
  readonly card: {
    readonly light: CardTokens;
    readonly dark: CardTokens;
  };
  readonly entity: {
    readonly light: EntityGradientTokens;
    readonly dark: EntityGradientTokens;
  };
  readonly panel: {
    readonly light: PanelTokens;
    readonly dark: PanelTokens;
  };
  readonly dataTable: {
    readonly light: DataTableTokens;
    readonly dark: DataTableTokens;
  };
  readonly effects: EffectTokens;
}

// Custom Theme Profile (User-Created)

export interface CustomThemeProfile {
  readonly id: string; // nanoid
  readonly name: string;
  readonly baseThemeId: BuiltInThemeId;
  readonly baseThemeVersion?: string; // Reserved for future pinning
  /** Background choice stays a preset id (animated/gradient/solid picker). */
  readonly backgroundPresetId: string;
  readonly colorMode: ColorMode;
  /**
   * The ONLY customization mechanism: a flat map of theme-owned CSS
   * variables (see THEME_TOKEN_KEYS). Color schemas / accent pairs are
   * editor-only presets that write into this map before save.
   */
  readonly tokenOverrides: Record<string, string>;
  readonly isFavorite: boolean;
  readonly lastUsedAt: string; // ISO 8601
  readonly createdAt: string;
  readonly updatedAt: string;
}

// Admin Theme (Full Customization)

export interface AdminTheme {
  readonly id: string;
  readonly tenantId: string;
  readonly name: string;
  readonly baseThemeId: BuiltInThemeId;
  /** Background choice stays a preset id; palette presets are editor-only. */
  readonly backgroundPresetId: string;
  /** Flat map — the ONLY override mechanism (theme-owned keys only) */
  readonly tokenOverrides: Record<string, string>;
  readonly typography?: {
    readonly displayFont: string;
    readonly bodyFont: string;
    readonly headingWeight: number;
    readonly bodyWeight: number;
  };
  readonly customBackgroundUrl?: string;
  readonly isPublished: boolean;
  readonly isDefault: boolean;
  readonly createdBy: string;
  readonly createdAt: string;
  readonly updatedAt: string;
}

// Organization Theme Policy

export interface TenantBranding {
  /** Favicon URL — shown in browser tab (recommended: 32x32 .ico or .png) */
  readonly faviconUrl: string | null;
  /** Small logo — shown in collapsed sidebar (recommended: 40x40 .svg or .png) */
  readonly smallLogoUrl: string | null;
  /** Full logo — shown in expanded sidebar, login page (recommended: max 200x60 .svg or .png) */
  readonly fullLogoUrl: string | null;
  /** Alt text for logos (for accessibility) */
  readonly logoAltText: string;
  /** Organization display name — fallback when no logo is set */
  readonly orgDisplayName: string;
}

export interface OrgThemePolicy {
  readonly tenantId: string;
  /** The default theme applied to new users */
  readonly defaultThemeId: ThemeId;
  readonly defaultColorMode: ColorMode;
  /** Org default for the "Reduce effects" accessibility/performance setting */
  readonly defaultReduceEffects: boolean;
  /** If set, user primary color is locked to this value */
  readonly lockedPrimaryColor: string | null;
  /** Built-in theme IDs hidden from users */
  readonly hiddenBuiltInThemes: readonly BuiltInThemeId[];
  /** Tenant branding assets */
  readonly branding: TenantBranding;
}

// Resolved Theme — The Final Output

/**
 * Every theme tier resolves to this single shape before CSS variable
 * application. This is the normalized output of the resolution pipeline.
 */
export interface ResolvedTheme {
  /** Metadata */
  readonly id: ThemeId;
  readonly tier: ThemeTier;
  readonly displayName: string;

  /** Active modes */
  readonly colorMode: ColorMode;
  /**
   * INTERNAL resolved surface tier — not a user preference. Computed from
   * the theme's authored `surfaceStyle` and the user's `reduceEffects`
   * setting: solid-first themes and reduced-effects sessions resolve
   * 'solid'; everything else resolves 'glass'.
   */
  readonly visualMode: VisualMode;
  /** The user's "Reduce effects" setting captured at resolution time. */
  readonly reduceEffects: boolean;
  readonly backgroundPresetId: string;
  /** Experience attributes of the underlying theme (base theme for custom/admin). */
  readonly experience: ThemeExperience;

  /** All resolved token groups */
  readonly colors: SemanticColors;
  readonly glass: GlassConfig;
  readonly solid: SolidConfig;
  readonly card: CardTokens;
  readonly entity: EntityGradientTokens;
  readonly panel: PanelTokens;
  readonly dataTable: DataTableTokens;
  readonly typography: TypographyPreset;
  readonly effects: EffectTokens;
  /**
   * Marker-colour tokens for this theme in its ACTIVE colour mode, complete:
   * every token present, every token carrying a non-empty hue ramp.
   *
   * Resolved rather than partial so consumers never have to default. Authored
   * per mode (see `config/marker-tokens.ts`) rather than derived from the
   * theme's primary — a hue rotation off one seed gives no guarantee that two
   * lane families stay tellable apart.
   */
  readonly markerPalette: import('./marker-tokens').MarkerTokenPalette;

  /** Status colors (derived from semantic colors) */
  readonly status: {
    readonly danger: string;
    readonly success: string;
    readonly warning: string;
  };

  /**
   * Validated overrides for theme-owned CSS variables that have no
   * structured field (derived tokens like `--color-primary-hover` or
   * `--surface-blur`). Populated by applyTokenOverrides(); applied by
   * resolveToCSS() as the final emission step.
   */
  readonly cssVarOverrides?: Record<string, string>;
}

// Store Types

/** Minimal previous theme state for undo support */
export interface PreviousThemeState {
  readonly themeId: ThemeId;
  readonly tier: ThemeTier;
  readonly colorMode: ColorMode;
  readonly reduceEffects: boolean;
}

/** User theme preference for backend sync */
export interface UserThemePreference {
  readonly activeThemeId: string;
  /**
   * Ownership tier of the active theme. Optional for backward
   * compatibility with records saved before tier was synced; restore
   * derives it from the id shape when absent.
   */
  readonly activeTier?: ThemeTier;
  readonly colorMode: ColorMode;
  readonly reduceEffects: boolean;
  readonly updatedAt: string; // ISO 8601
}

// Constants

/** All built-in theme IDs — the curated primary set first, community recreations after. */
export const BUILT_IN_THEME_IDS: readonly BuiltInThemeId[] = [
  'classic',
  'slate',
  'mist',
  'aurora',
  'frost',
  'obsidian',
  'neon',
  'waves',
  'silk',
  'brutalist',
  'catppuccin',
  'tokyo-night',
  'dracula',
  'nord',
] as const;

/** Check if a string is a valid BuiltInThemeId */
export function isBuiltInThemeId(id: string): id is BuiltInThemeId {
  return (BUILT_IN_THEME_IDS as readonly string[]).includes(id);
}
