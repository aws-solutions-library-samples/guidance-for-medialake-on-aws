import { newThemes } from './themes-new';

export type ThemeName =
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
export type ThemeMode = 'light' | 'dark';

/**
 * User-customizable color overrides
 * Users can override any of these properties to personalize their theme
 */
export interface UserThemeOverrides {
  primary?: string;
  secondary?: string;
  accent?: string;
  cardFill?: string;
  cardBorder?: string;
  surfaceTint?: string;
}

/**
 * Keys that users can customize
 */
export type CustomizableColorKey = keyof UserThemeOverrides;

export const customizableColorKeys: CustomizableColorKey[] = [
  'primary',
  'secondary',
  'accent',
  'cardFill',
  'cardBorder',
  'surfaceTint',
];

/**
 * Color preset configurations for quick customization
 */
export interface ColorPreset {
  name: string;
  description: string;
  colors: UserThemeOverrides;
}

export const colorPresets: Record<string, ColorPreset> = {
  corporate: {
    name: 'Corporate',
    description: 'Professional blue tones',
    colors: {
      primary: '#0066cc',
      secondary: '#004499',
      accent: '#ff6600',
    },
  },
  nature: {
    name: 'Nature',
    description: 'Earthy green palette',
    colors: {
      primary: '#2d5a27',
      secondary: '#1a3518',
      accent: '#f4a460',
    },
  },
  sunset: {
    name: 'Sunset',
    description: 'Warm orange and red',
    colors: {
      primary: '#ff6b6b',
      secondary: '#ee5253',
      accent: '#feca57',
    },
  },
  ocean: {
    name: 'Ocean',
    description: 'Cool blue waves',
    colors: {
      primary: '#0984e3',
      secondary: '#74b9ff',
      accent: '#00cec9',
    },
  },
  lavender: {
    name: 'Lavender',
    description: 'Soft purple tones',
    colors: {
      primary: '#9b59b6',
      secondary: '#8e44ad',
      accent: '#e91e63',
    },
  },
  midnight: {
    name: 'Midnight',
    description: 'Deep dark tones',
    colors: {
      primary: '#2c3e50',
      secondary: '#34495e',
      accent: '#e74c3c',
    },
  },
};

/**
 * Panel theme configuration for sidebar panels (metadata panels, slide panels).
 * Uses opaque/near-opaque backgrounds for a solid, layered look distinct from glass tokens.
 */
export interface PanelThemeConfig {
  background: string;
  border: string;
  headerBackground: string;
  headerBorder: string;
  sectionBackground: string;
  sectionBorder: string;
  inputBackground: string;
  inputBorder: string;
}

/**
 * Data table theme configuration for row states, headers, borders, and status colors
 */
export interface DataTableThemeConfig {
  rowSelectedBg: string;
  rowSelectedHoverBg: string;
  rowHoverBg: string;
  headerBg: string;
  groupBg: string;
  groupHoverBg: string;
  groupExpandedBg: string;
  sortColor: string;
  focusRing: string;
  focusRingOffset: string;
  resizeHandle: string;
  resizeHandleActive: string;
  borderSubtle: string;
  borderMedium: string;
  textPrimary: string;
  textSecondary: string;
  textMuted: string;
  statusSuccessBg: string;
  statusSuccessText: string;
  statusWarningBg: string;
  statusWarningText: string;
  statusErrorBg: string;
  statusErrorText: string;
  statusInfoBg: string;
  statusInfoText: string;
  statusNeutralBg: string;
  statusNeutralText: string;
}

/**
 * Typography configuration per theme.
 *
 * Each theme defines a display font (headings, titles) and a body font (paragraphs, UI text).
 * Additional properties control weight and spacing to give each theme a distinct typographic feel.
 */
export interface ThemeTypography {
  /** CSS font-family string for headings / display text */
  displayFont: string;
  /** CSS font-family string for body / UI text */
  bodyFont: string;
  /** font-weight for headings (e.g. 700) */
  headingWeight: number;
  /** font-weight for body text (e.g. 400) */
  bodyWeight: number;
  /** letter-spacing for headings in em (e.g. '-0.02em') */
  headingTracking: string;
  /** letter-spacing for body text in em */
  bodyTracking: string;
}

/**
 * Solid (opaque) surface configuration for a single color mode.
 * All background and border values must be fully opaque hex colors (no alpha).
 * The shadow field may use rgba since it's a box-shadow value.
 */
export interface SolidConfig {
  background: string;
  border: string;
  hoverBackground: string;
  hoverBorder: string;
  shadow: string;
}

/**
 * Glass mode configuration for a single color mode.
 * Required fields define the base glass surface appearance.
 * Optional fields control premium glassmorphism effects with sensible defaults applied in ThemeContext.
 */
export interface GlassModeConfig {
  background: string;
  border: string;
  opacity: number;
  hoverBackground: string;
  hoverBorder: string;
  shadow: string;

  /** Backdrop saturation boost. Default '180%'. Set '100%' for no effect. */
  saturate?: string;
  /** Elevated surface saturation. Default '200%'. */
  elevatedSaturate?: string;
  /** Inner shadow for top-edge highlight. Default varies by mode. */
  innerShadow?: string;
  /** Noise texture opacity 0–1. Default 0.03. Set 0 for no noise. */
  noiseOpacity?: number;
}

export interface ThemeConfig {
  name: ThemeName;
  displayName: string;
  description: string;
  typography: ThemeTypography;
  /**
   * BackgroundPreset id this theme opens with. Curated built-ins author
   * this explicitly (no accidental fallback behavior); the store adapter
   * still tolerates omission for community themes.
   */
  defaultBackground?: string;
  /**
   * Authored surface identity. `'solid'` marks a solid-first theme
   * (classic, brutalist); `'hybrid'` themes resolve the glass tier with
   * restrained authored values; omitted/`'glass'` is full glass.
   */
  surfaceStyle?: 'glass' | 'solid' | 'hybrid';
  /**
   * Experience attributes — how the theme feels beyond color (density,
   * chrome glass, shadows, motion, typographic voice). Optional at the
   * config layer; the store adapter fills defaults.
   */
  experience?: import('./theme-types').ThemeExperience;
  colors: {
    light: {
      primary: string;
      secondary: string;
      accent: string;
      background: string;
      surface: string;
      border: string;
      text: string;
      textSecondary: string;
    };
    dark: {
      primary: string;
      secondary: string;
      accent: string;
      background: string;
      surface: string;
      border: string;
      text: string;
      textSecondary: string;
    };
  };
  glass: {
    light: GlassModeConfig;
    dark: GlassModeConfig;
  };
  solid: {
    light: SolidConfig;
    dark: SolidConfig;
  };
  card: {
    light: {
      background: string;
      border: string;
      hoverBackground: string;
      hoverBorder: string;
      footerBackground: string;
      footerBorder: string;
      mediaBackground: string;
      mediaPlaceholder: string;
      mediaIcon: string;
      badgeBackground: string;
      badgeText: string;
      selectedRing: string;
    };
    dark: {
      background: string;
      border: string;
      hoverBackground: string;
      hoverBorder: string;
      footerBackground: string;
      footerBorder: string;
      mediaBackground: string;
      mediaPlaceholder: string;
      mediaIcon: string;
      badgeBackground: string;
      badgeText: string;
      selectedRing: string;
    };
  };
  entity: {
    light: {
      personGradientFrom: string;
      personGradientTo: string;
      orgGradientFrom: string;
      orgGradientTo: string;
      locationGradientFrom: string;
      locationGradientTo: string;
      interviewGradientFrom: string;
      interviewGradientTo: string;
      defaultGradientFrom: string;
      defaultGradientTo: string;
    };
    dark: {
      personGradientFrom: string;
      personGradientTo: string;
      orgGradientFrom: string;
      orgGradientTo: string;
      locationGradientFrom: string;
      locationGradientTo: string;
      interviewGradientFrom: string;
      interviewGradientTo: string;
      defaultGradientFrom: string;
      defaultGradientTo: string;
    };
  };
  panel: {
    light: PanelThemeConfig;
    dark: PanelThemeConfig;
  };
  dataTable: {
    light: DataTableThemeConfig;
    dark: DataTableThemeConfig;
  };
  effects: {
    blur: string;
    shadow: string;
    glow: string;
  };
}

export const themes: Record<ThemeName, ThemeConfig> = {
  aurora: {
    name: 'aurora',
    displayName: 'Aurora',
    description: 'Flagship premium glass over a northern-lights backdrop',
    typography: {
      displayFont: "'Plus Jakarta Sans', sans-serif",
      bodyFont: "'Plus Jakarta Sans', sans-serif",
      headingWeight: 700,
      bodyWeight: 400,
      headingTracking: '-0.025em',
      bodyTracking: '-0.01em',
    },
    defaultBackground: 'aurora-gradient',
    surfaceStyle: 'glass',
    experience: {
      density: 'balanced',
      surfaceStyle: 'glass',
      chromeGlassLevel: 'strong',
      shadowProfile: 'deep',
      motionProfile: 'expressive',
      typographyMood: 'neutral',
    },
    colors: {
      light: {
        // Interactive brand hue — 5.2:1 with white ink as a fill
        primary: '#2563eb',
        // Supporting hue, text-safe on white (7.1:1) — violet-700
        secondary: '#6d28d9',
        // Highlight/data-viz only, never interactive controls — cyan-600
        accent: '#0891b2',
        background: '#ffffff',
        surface: '#f8fafc',
        border: '#e2e8f0',
        text: '#1e293b',
        textSecondary: '#64748b',
      },
      dark: {
        // Fills stay identical across modes; text variants come from
        // --color-primary-text (derived, AA-safe on the dark background)
        primary: '#2563eb',
        secondary: '#a78bfa',
        accent: '#22d3ee',
        background: '#0f172a',
        surface: '#1e293b',
        border: '#334155',
        text: '#f1f5f9',
        textSecondary: '#cbd5e1',
      },
    },
    glass: {
      // Flagship glass — production values: premium, not loud. Light mode
      // keeps a milkier fill for legibility over the vivid backdrop.
      light: {
        background: 'rgba(255, 255, 255, 0.72)',
        border: 'rgba(255, 255, 255, 0.25)',
        opacity: 0.72,
        hoverBackground: 'rgba(255, 255, 255, 0.82)',
        hoverBorder: 'rgba(255, 255, 255, 0.35)',
        shadow: 'rgba(0, 0, 0, 0.18)',
        saturate: '160%',
        elevatedSaturate: '175%',
        innerShadow: 'inset 0 1px 0 rgba(255, 255, 255, 0.28)',
        noiseOpacity: 0.03,
      },
      dark: {
        // Near-black tinted fill (slate-950 family) instead of white haze —
        // reads as expensive smoked glass over the aurora mesh.
        background: 'rgba(17, 25, 40, 0.52)',
        border: 'rgba(255, 255, 255, 0.11)',
        opacity: 0.52,
        hoverBackground: 'rgba(26, 36, 54, 0.62)',
        hoverBorder: 'rgba(255, 255, 255, 0.18)',
        shadow: 'rgba(0, 0, 0, 0.40)',
        saturate: '165%',
        elevatedSaturate: '180%',
        innerShadow: 'inset 0 1px 0 rgba(255, 255, 255, 0.10)',
        noiseOpacity: 0.03,
      },
    },
    solid: {
      light: {
        background: '#f8fafc',
        border: '#e2e8f0',
        hoverBackground: '#f1f5f9',
        hoverBorder: '#cbd5e1',
        shadow: 'rgba(0, 0, 0, 0.08)',
      },
      dark: {
        background: '#1e293b',
        border: '#334155',
        hoverBackground: '#273548',
        hoverBorder: '#475569',
        shadow: 'rgba(0, 0, 0, 0.25)',
      },
    },
    card: {
      light: {
        background: 'rgba(255, 255, 255, 0.70)',
        border: 'rgba(0, 0, 0, 0.08)',
        hoverBackground: 'rgba(255, 255, 255, 0.90)',
        hoverBorder: 'rgba(0, 0, 0, 0.12)',
        footerBackground: 'rgba(0, 0, 0, 0.06)',
        footerBorder: 'rgba(0, 0, 0, 0.08)',
        mediaBackground: '#f4f4f5',
        mediaPlaceholder: '#e4e4e7',
        mediaIcon: 'rgba(0,0,0,0.15)',
        badgeBackground: 'rgba(0,0,0,0.6)',
        badgeText: '#ffffff',
        selectedRing: 'var(--color-primary)',
      },
      dark: {
        background: 'rgba(30, 30, 45, 0.65)',
        border: 'rgba(255, 255, 255, 0.08)',
        hoverBackground: 'rgba(40, 42, 58, 0.75)',
        hoverBorder: 'rgba(255, 255, 255, 0.12)',
        footerBackground: 'rgba(0, 0, 0, 0.40)',
        footerBorder: 'rgba(255, 255, 255, 0.10)',
        mediaBackground: '#1e293b',
        mediaPlaceholder: '#334155',
        mediaIcon: 'rgba(255,255,255,0.15)',
        badgeBackground: 'rgba(0,0,0,0.7)',
        badgeText: '#ffffff',
        selectedRing: 'var(--color-primary)',
      },
    },
    entity: {
      light: {
        personGradientFrom: '#e0e7ff',
        personGradientTo: '#c7d2fe',
        orgGradientFrom: '#dcfce7',
        orgGradientTo: '#bbf7d0',
        locationGradientFrom: '#fee2e2',
        locationGradientTo: '#fecaca',
        interviewGradientFrom: '#fef3c7',
        interviewGradientTo: '#fde68a',
        defaultGradientFrom: '#f1f5f9',
        defaultGradientTo: '#e2e8f0',
      },
      dark: {
        personGradientFrom: '#312e81',
        personGradientTo: '#3730a3',
        orgGradientFrom: '#14532d',
        orgGradientTo: '#166534',
        locationGradientFrom: '#7f1d1d',
        locationGradientTo: '#991b1b',
        interviewGradientFrom: '#78350f',
        interviewGradientTo: '#92400e',
        defaultGradientFrom: '#1e293b',
        defaultGradientTo: '#334155',
      },
    },
    panel: {
      light: {
        background: 'rgba(248, 250, 252, 0.95)',
        border: 'rgba(0, 0, 0, 0.10)',
        headerBackground: 'rgba(241, 245, 249, 0.97)',
        headerBorder: 'rgba(0, 0, 0, 0.08)',
        sectionBackground: 'rgba(255, 255, 255, 0.80)',
        sectionBorder: 'rgba(0, 0, 0, 0.06)',
        inputBackground: 'rgba(255, 255, 255, 0.90)',
        inputBorder: 'rgba(0, 0, 0, 0.10)',
      },
      dark: {
        background: 'rgba(15, 17, 23, 0.97)',
        border: 'rgba(255, 255, 255, 0.08)',
        headerBackground: 'rgba(15, 17, 23, 0.98)',
        headerBorder: 'rgba(255, 255, 255, 0.06)',
        sectionBackground: 'rgba(26, 29, 39, 0.90)',
        sectionBorder: 'rgba(255, 255, 255, 0.06)',
        inputBackground: 'rgba(26, 29, 39, 0.95)',
        inputBorder: 'rgba(255, 255, 255, 0.08)',
      },
    },
    dataTable: {
      light: {
        rowSelectedBg: 'rgba(59, 130, 246, 0.12)',
        rowSelectedHoverBg: 'rgba(59, 130, 246, 0.18)',
        rowHoverBg: 'rgba(0, 0, 0, 0.04)',
        headerBg: 'rgba(248, 250, 252, 0.9)',
        groupBg: 'rgba(241, 245, 249, 0.8)',
        groupHoverBg: 'rgba(226, 232, 240, 0.9)',
        groupExpandedBg: 'rgba(219, 234, 254, 0.6)',
        sortColor: '#3b82f6',
        focusRing: 'rgba(59, 130, 246, 0.5)',
        focusRingOffset: 'rgba(255, 255, 255, 0.8)',
        resizeHandle: 'rgba(59, 130, 246, 0.4)',
        resizeHandleActive: '#3b82f6',
        borderSubtle: 'rgba(0, 0, 0, 0.06)',
        borderMedium: 'rgba(0, 0, 0, 0.1)',
        textPrimary: '#1e293b',
        textSecondary: '#64748b',
        textMuted: '#94a3b8',
        statusSuccessBg: 'rgba(34, 197, 94, 0.15)',
        statusSuccessText: '#15803d',
        statusWarningBg: 'rgba(234, 179, 8, 0.15)',
        statusWarningText: '#a16207',
        statusErrorBg: 'rgba(239, 68, 68, 0.15)',
        statusErrorText: '#dc2626',
        statusInfoBg: 'rgba(59, 130, 246, 0.15)',
        statusInfoText: '#2563eb',
        statusNeutralBg: 'rgba(100, 116, 139, 0.15)',
        statusNeutralText: '#475569',
      },
      dark: {
        rowSelectedBg: 'rgba(96, 165, 250, 0.15)',
        rowSelectedHoverBg: 'rgba(96, 165, 250, 0.22)',
        rowHoverBg: 'rgba(255, 255, 255, 0.05)',
        headerBg: 'rgba(30, 41, 59, 0.9)',
        groupBg: 'rgba(51, 65, 85, 0.6)',
        groupHoverBg: 'rgba(71, 85, 105, 0.7)',
        groupExpandedBg: 'rgba(96, 165, 250, 0.15)',
        sortColor: '#60a5fa',
        focusRing: 'rgba(96, 165, 250, 0.5)',
        focusRingOffset: 'rgba(15, 23, 42, 0.8)',
        resizeHandle: 'rgba(96, 165, 250, 0.4)',
        resizeHandleActive: '#60a5fa',
        borderSubtle: 'rgba(255, 255, 255, 0.06)',
        borderMedium: 'rgba(255, 255, 255, 0.1)',
        textPrimary: '#f1f5f9',
        textSecondary: '#cbd5e1',
        textMuted: '#64748b',
        statusSuccessBg: 'rgba(34, 197, 94, 0.2)',
        statusSuccessText: '#4ade80',
        statusWarningBg: 'rgba(234, 179, 8, 0.2)',
        statusWarningText: '#facc15',
        statusErrorBg: 'rgba(239, 68, 68, 0.2)',
        statusErrorText: '#f87171',
        statusInfoBg: 'rgba(96, 165, 250, 0.2)',
        statusInfoText: '#93c5fd',
        statusNeutralBg: 'rgba(148, 163, 184, 0.2)',
        statusNeutralText: '#cbd5e1',
      },
    },
    effects: {
      // 16px — the strongest blur in the curated set (flagship), at the
      // legibility ceiling enforced by BLUR_MAX_PX.
      blur: 'backdrop-blur-lg',
      shadow: 'shadow-[0_8px_32px_rgba(0,0,0,0.2)]',
      glow: 'hover:drop-shadow-[0_0_8px_rgba(96,165,250,0.4)]',
    },
  },
  neon: {
    name: 'neon',
    displayName: 'Neon',
    description: 'Dark atmospheric base with controlled electric accents',
    typography: {
      displayFont: "'Outfit', sans-serif",
      bodyFont: "'Outfit', sans-serif",
      headingWeight: 800,
      bodyWeight: 400,
      headingTracking: '-0.04em',
      bodyTracking: '-0.01em',
    },
    defaultBackground: 'neon-city',
    // Hybrid: neon color lives on actions/focus/chips — surfaces stay dark
    // and steady. Modern cyber / creative-tool energy, not arcade UI.
    surfaceStyle: 'hybrid',
    experience: {
      density: 'balanced',
      surfaceStyle: 'hybrid',
      chromeGlassLevel: 'medium',
      shadowProfile: 'soft',
      motionProfile: 'default',
      typographyMood: 'bold',
    },
    colors: {
      light: {
        // Light-mode neon: darker, ink-safe electric hues. The raw dark-mode
        // neons are illegible on white surfaces.
        primary: '#d6006c',
        secondary: '#0f766e',
        accent: '#0073d6',
        background: '#f4f4f5',
        surface: '#ffffff',
        border: '#d4d4d8',
        text: '#18181b',
        textSecondary: '#52525b',
      },
      dark: {
        // Toned down: magenta/cyan accents on a deep blue-black base —
        // the full-saturation #ff0080/#00ff88 pair is retired.
        primary: '#f43f8e',
        secondary: '#22d3ee',
        accent: '#818cf8',
        background: '#0a0a14',
        surface: '#14141f',
        border: '#2a2a3a',
        text: '#f4f4f5',
        textSecondary: '#a1a1b5',
      },
    },
    glass: {
      light: {
        background: 'rgba(255, 255, 255, 0.82)',
        border: 'rgba(24, 24, 27, 0.12)',
        opacity: 0.82,
        hoverBackground: 'rgba(255, 255, 255, 0.9)',
        hoverBorder: 'rgba(214, 0, 108, 0.30)',
        shadow: 'rgba(0, 0, 0, 0.15)',
        saturate: '150%',
        elevatedSaturate: '165%',
        innerShadow: 'inset 0 1px 0 rgba(255, 255, 255, 0.25)',
        noiseOpacity: 0.02,
      },
      dark: {
        // Neutral dark glass — neon color arrives via accents, never as
        // giant glowing panels. Green borders everywhere are retired.
        background: 'rgba(13, 13, 26, 0.55)',
        border: 'rgba(255, 255, 255, 0.10)',
        opacity: 0.55,
        hoverBackground: 'rgba(22, 22, 38, 0.65)',
        hoverBorder: 'rgba(244, 63, 142, 0.35)',
        shadow: 'rgba(0, 0, 0, 0.40)',
        saturate: '150%',
        elevatedSaturate: '165%',
        innerShadow: 'inset 0 1px 0 rgba(255, 255, 255, 0.08)',
        noiseOpacity: 0.03,
      },
    },
    solid: {
      light: {
        background: '#ffffff',
        border: '#d4d4d8',
        hoverBackground: '#f5f5f6',
        hoverBorder: '#b8b8c0',
        shadow: 'rgba(0, 0, 0, 0.10)',
      },
      dark: {
        background: '#14141f',
        border: '#2a2a3a',
        hoverBackground: '#1b1b29',
        hoverBorder: '#3a3a4e',
        shadow: 'rgba(0, 0, 0, 0.40)',
      },
    },
    card: {
      // Neutral card chrome — the magenta accent appears only on hover
      // borders and selection, never as ambient card tinting.
      light: {
        background: 'rgba(255, 255, 255, 0.85)',
        border: 'rgba(24, 24, 27, 0.10)',
        hoverBackground: 'rgba(255, 255, 255, 0.92)',
        hoverBorder: 'rgba(214, 0, 108, 0.30)',
        footerBackground: 'rgba(0, 0, 0, 0.06)',
        footerBorder: 'rgba(24, 24, 27, 0.08)',
        mediaBackground: '#f4f4f5',
        mediaPlaceholder: '#d4d4d8',
        mediaIcon: 'rgba(0,0,0,0.15)',
        badgeBackground: 'rgba(0,0,0,0.6)',
        badgeText: '#ffffff',
        selectedRing: 'var(--color-primary)',
      },
      dark: {
        background: 'rgba(15, 15, 26, 0.70)',
        border: 'rgba(255, 255, 255, 0.09)',
        hoverBackground: 'rgba(22, 22, 36, 0.80)',
        hoverBorder: 'rgba(244, 63, 142, 0.35)',
        footerBackground: 'rgba(0, 0, 0, 0.45)',
        footerBorder: 'rgba(255, 255, 255, 0.08)',
        mediaBackground: '#14141f',
        mediaPlaceholder: '#2a2a3a',
        mediaIcon: 'rgba(255,255,255,0.15)',
        badgeBackground: 'rgba(0,0,0,0.7)',
        badgeText: '#ffffff',
        selectedRing: 'var(--color-primary)',
      },
    },
    entity: {
      light: {
        personGradientFrom: '#fce7f3',
        personGradientTo: '#fbcfe8',
        orgGradientFrom: '#d1fae5',
        orgGradientTo: '#a7f3d0',
        locationGradientFrom: '#dbeafe',
        locationGradientTo: '#bfdbfe',
        interviewGradientFrom: '#fef3c7',
        interviewGradientTo: '#fde68a',
        defaultGradientFrom: '#f0f0f0',
        defaultGradientTo: '#d0d0d0',
      },
      dark: {
        personGradientFrom: '#831843',
        personGradientTo: '#9d174d',
        orgGradientFrom: '#064e3b',
        orgGradientTo: '#065f46',
        locationGradientFrom: '#1e3a5f',
        locationGradientTo: '#1e40af',
        interviewGradientFrom: '#78350f',
        interviewGradientTo: '#92400e',
        defaultGradientFrom: '#1a1a1a',
        defaultGradientTo: '#333333',
      },
    },
    panel: {
      light: {
        background: 'rgba(244, 244, 245, 0.95)',
        border: 'rgba(24, 24, 27, 0.10)',
        headerBackground: 'rgba(238, 238, 240, 0.97)',
        headerBorder: 'rgba(24, 24, 27, 0.08)',
        sectionBackground: 'rgba(255, 255, 255, 0.85)',
        sectionBorder: 'rgba(24, 24, 27, 0.06)',
        inputBackground: 'rgba(255, 255, 255, 0.90)',
        inputBorder: 'rgba(24, 24, 27, 0.12)',
      },
      dark: {
        background: 'rgba(10, 10, 18, 0.97)',
        border: 'rgba(255, 255, 255, 0.09)',
        headerBackground: 'rgba(10, 10, 18, 0.98)',
        headerBorder: 'rgba(255, 255, 255, 0.07)',
        sectionBackground: 'rgba(18, 18, 30, 0.90)',
        sectionBorder: 'rgba(255, 255, 255, 0.06)',
        inputBackground: 'rgba(18, 18, 30, 0.95)',
        inputBorder: 'rgba(255, 255, 255, 0.10)',
      },
    },
    dataTable: {
      // Neon lives in selection/sort/focus markers only; table chrome is
      // neutral so dense data stays readable.
      light: {
        rowSelectedBg: 'rgba(214, 0, 108, 0.10)',
        rowSelectedHoverBg: 'rgba(214, 0, 108, 0.15)',
        rowHoverBg: 'rgba(0, 0, 0, 0.04)',
        headerBg: 'rgba(255, 255, 255, 0.95)',
        groupBg: 'rgba(244, 244, 245, 0.9)',
        groupHoverBg: 'rgba(0, 0, 0, 0.05)',
        groupExpandedBg: 'rgba(214, 0, 108, 0.10)',
        sortColor: '#c2005f',
        focusRing: 'rgba(214, 0, 108, 0.45)',
        focusRingOffset: 'rgba(255, 255, 255, 0.9)',
        resizeHandle: 'rgba(214, 0, 108, 0.35)',
        resizeHandleActive: '#d6006c',
        borderSubtle: 'rgba(0, 0, 0, 0.06)',
        borderMedium: 'rgba(0, 0, 0, 0.10)',
        textPrimary: '#18181b',
        textSecondary: '#52525b',
        textMuted: '#8e8e99',
        statusSuccessBg: 'rgba(15, 118, 110, 0.12)',
        statusSuccessText: '#0f766e',
        statusWarningBg: 'rgba(180, 83, 9, 0.12)',
        statusWarningText: '#b45309',
        statusErrorBg: 'rgba(194, 0, 95, 0.12)',
        statusErrorText: '#c2005f',
        statusInfoBg: 'rgba(0, 115, 214, 0.12)',
        statusInfoText: '#0064ba',
        statusNeutralBg: 'rgba(82, 82, 91, 0.12)',
        statusNeutralText: '#52525b',
      },
      dark: {
        rowSelectedBg: 'rgba(244, 63, 142, 0.16)',
        rowSelectedHoverBg: 'rgba(244, 63, 142, 0.24)',
        rowHoverBg: 'rgba(255, 255, 255, 0.04)',
        headerBg: 'rgba(16, 16, 28, 0.95)',
        groupBg: 'rgba(26, 26, 42, 0.8)',
        groupHoverBg: 'rgba(255, 255, 255, 0.06)',
        groupExpandedBg: 'rgba(244, 63, 142, 0.16)',
        sortColor: '#f43f8e',
        focusRing: 'rgba(34, 211, 238, 0.50)',
        focusRingOffset: 'rgba(10, 10, 20, 0.9)',
        resizeHandle: 'rgba(34, 211, 238, 0.35)',
        resizeHandleActive: '#22d3ee',
        borderSubtle: 'rgba(255, 255, 255, 0.07)',
        borderMedium: 'rgba(255, 255, 255, 0.12)',
        textPrimary: '#f4f4f5',
        textSecondary: '#a1a1b5',
        textMuted: '#71718a',
        statusSuccessBg: 'rgba(45, 212, 191, 0.16)',
        statusSuccessText: '#2dd4bf',
        statusWarningBg: 'rgba(250, 204, 21, 0.16)',
        statusWarningText: '#facc15',
        statusErrorBg: 'rgba(244, 63, 142, 0.18)',
        statusErrorText: '#f8719d',
        statusInfoBg: 'rgba(34, 211, 238, 0.16)',
        statusInfoText: '#22d3ee',
        statusNeutralBg: 'rgba(161, 161, 181, 0.16)',
        statusNeutralText: '#c4c4d4',
      },
    },
    effects: {
      // 12px mid blur; the omnidirectional 20px magenta halo and the
      // 0.8-alpha green glow are retired — one restrained hover glow only.
      blur: 'backdrop-blur-md',
      shadow: 'shadow-[0_8px_32px_rgba(0,0,0,0.35)]',
      glow: 'hover:drop-shadow-[0_0_10px_rgba(244,63,142,0.35)]',
    },
  },
  waves: {
    name: 'waves',
    displayName: 'Waves',
    description: 'Calm blue-teal glass with an aquatic flowing backdrop',
    typography: {
      displayFont: "'Sora', sans-serif",
      bodyFont: "'Sora', sans-serif",
      headingWeight: 700,
      bodyWeight: 400,
      headingTracking: '-0.02em',
      bodyTracking: '0em',
    },
    defaultBackground: 'ocean-waves',
    surfaceStyle: 'glass',
    experience: {
      density: 'balanced',
      surfaceStyle: 'glass',
      chromeGlassLevel: 'medium',
      shadowProfile: 'soft',
      motionProfile: 'default',
      typographyMood: 'neutral',
    },
    colors: {
      // Cooler and more serene than aurora: blue-teal, no purple/pink.
      light: {
        primary: '#0284c7',
        secondary: '#0d9488',
        accent: '#06b6d4',
        background: '#f0f9ff',
        surface: '#e0f2fe',
        border: '#bae6fd',
        text: '#0f2a3d',
        textSecondary: '#41586b',
      },
      dark: {
        primary: '#38bdf8',
        secondary: '#2dd4bf',
        accent: '#22d3ee',
        background: '#081826',
        surface: '#0e2334',
        border: '#1d3d54',
        text: '#e8f4fb',
        textSecondary: '#a5c4d6',
      },
    },
    glass: {
      light: {
        background: 'rgba(255, 255, 255, 0.68)',
        border: 'rgba(255, 255, 255, 0.30)',
        opacity: 0.68,
        hoverBackground: 'rgba(255, 255, 255, 0.78)',
        hoverBorder: 'rgba(14, 116, 144, 0.28)',
        shadow: 'rgba(8, 51, 68, 0.16)',
        saturate: '145%',
        elevatedSaturate: '160%',
        innerShadow: 'inset 0 1px 0 rgba(255, 255, 255, 0.30)',
        noiseOpacity: 0.02,
      },
      dark: {
        // Deep-sea tinted fill — calmer, lower-contrast emotional tone
        // than aurora's smoked slate.
        background: 'rgba(10, 30, 44, 0.50)',
        border: 'rgba(148, 226, 246, 0.12)',
        opacity: 0.5,
        hoverBackground: 'rgba(15, 41, 59, 0.60)',
        hoverBorder: 'rgba(148, 226, 246, 0.20)',
        shadow: 'rgba(2, 16, 26, 0.40)',
        saturate: '150%',
        elevatedSaturate: '165%',
        innerShadow: 'inset 0 1px 0 rgba(148, 226, 246, 0.10)',
        noiseOpacity: 0.02,
      },
    },
    solid: {
      light: {
        background: '#e0f2fe',
        border: '#bae6fd',
        hoverBackground: '#d3ecfc',
        hoverBorder: '#7dd3fc',
        shadow: 'rgba(8, 51, 68, 0.10)',
      },
      dark: {
        background: '#0e2334',
        border: '#1d3d54',
        hoverBackground: '#132c40',
        hoverBorder: '#2a5273',
        shadow: 'rgba(2, 16, 26, 0.35)',
      },
    },
    card: {
      light: {
        background: 'rgba(255, 255, 255, 0.72)',
        border: 'rgba(14, 116, 144, 0.12)',
        hoverBackground: 'rgba(255, 255, 255, 0.84)',
        hoverBorder: 'rgba(14, 116, 144, 0.22)',
        footerBackground: 'rgba(8, 51, 68, 0.05)',
        footerBorder: 'rgba(14, 116, 144, 0.10)',
        mediaBackground: '#e8f5fd',
        mediaPlaceholder: '#cbe8f8',
        mediaIcon: 'rgba(8,51,68,0.18)',
        badgeBackground: 'rgba(8,29,42,0.6)',
        badgeText: '#ffffff',
        selectedRing: 'var(--color-primary)',
      },
      dark: {
        background: 'rgba(12, 33, 48, 0.65)',
        border: 'rgba(148, 226, 246, 0.08)',
        hoverBackground: 'rgba(17, 43, 62, 0.75)',
        hoverBorder: 'rgba(148, 226, 246, 0.14)',
        footerBackground: 'rgba(2, 16, 26, 0.40)',
        footerBorder: 'rgba(148, 226, 246, 0.08)',
        mediaBackground: '#0e2334',
        mediaPlaceholder: '#1d3d54',
        mediaIcon: 'rgba(232,244,251,0.15)',
        badgeBackground: 'rgba(2,16,26,0.7)',
        badgeText: '#ffffff',
        selectedRing: 'var(--color-primary)',
      },
    },
    entity: {
      // Aquatic family: blue/teal/cyan tones, no purple/pink drift.
      light: {
        personGradientFrom: '#dbeafe',
        personGradientTo: '#bfdbfe',
        orgGradientFrom: '#ccfbf1',
        orgGradientTo: '#99f6e4',
        locationGradientFrom: '#cffafe',
        locationGradientTo: '#a5f3fc',
        interviewGradientFrom: '#e0f2fe',
        interviewGradientTo: '#bae6fd',
        defaultGradientFrom: '#f0f9ff',
        defaultGradientTo: '#e0f2fe',
      },
      dark: {
        personGradientFrom: '#0c4a6e',
        personGradientTo: '#075985',
        orgGradientFrom: '#134e4a',
        orgGradientTo: '#115e59',
        locationGradientFrom: '#164e63',
        locationGradientTo: '#155e75',
        interviewGradientFrom: '#0e3a54',
        interviewGradientTo: '#12496a',
        defaultGradientFrom: '#0e2334',
        defaultGradientTo: '#1d3d54',
      },
    },
    panel: {
      light: {
        background: 'rgba(240, 249, 255, 0.95)',
        border: 'rgba(14, 116, 144, 0.12)',
        headerBackground: 'rgba(224, 242, 254, 0.97)',
        headerBorder: 'rgba(14, 116, 144, 0.08)',
        sectionBackground: 'rgba(255, 255, 255, 0.80)',
        sectionBorder: 'rgba(14, 116, 144, 0.06)',
        inputBackground: 'rgba(255, 255, 255, 0.85)',
        inputBorder: 'rgba(14, 116, 144, 0.10)',
      },
      dark: {
        background: 'rgba(9, 25, 37, 0.97)',
        border: 'rgba(148, 226, 246, 0.08)',
        headerBackground: 'rgba(9, 25, 37, 0.98)',
        headerBorder: 'rgba(148, 226, 246, 0.06)',
        sectionBackground: 'rgba(14, 35, 52, 0.90)',
        sectionBorder: 'rgba(148, 226, 246, 0.06)',
        inputBackground: 'rgba(14, 35, 52, 0.95)',
        inputBorder: 'rgba(148, 226, 246, 0.08)',
      },
    },
    dataTable: {
      light: {
        rowSelectedBg: 'rgba(2, 132, 199, 0.10)',
        rowSelectedHoverBg: 'rgba(2, 132, 199, 0.16)',
        rowHoverBg: 'rgba(8, 51, 68, 0.04)',
        headerBg: 'rgba(240, 249, 255, 0.9)',
        groupBg: 'rgba(224, 242, 254, 0.8)',
        groupHoverBg: 'rgba(186, 230, 253, 0.9)',
        groupExpandedBg: 'rgba(2, 132, 199, 0.10)',
        sortColor: '#0369a1',
        focusRing: 'rgba(2, 132, 199, 0.45)',
        focusRingOffset: 'rgba(255, 255, 255, 0.85)',
        resizeHandle: 'rgba(2, 132, 199, 0.35)',
        resizeHandleActive: '#0284c7',
        borderSubtle: 'rgba(8, 51, 68, 0.07)',
        borderMedium: 'rgba(8, 51, 68, 0.12)',
        textPrimary: '#0f2a3d',
        textSecondary: '#41586b',
        textMuted: '#7d97a8',
        statusSuccessBg: 'rgba(13, 148, 136, 0.14)',
        statusSuccessText: '#0f766e',
        statusWarningBg: 'rgba(180, 83, 9, 0.14)',
        statusWarningText: '#b45309',
        statusErrorBg: 'rgba(220, 38, 38, 0.12)',
        statusErrorText: '#dc2626',
        statusInfoBg: 'rgba(2, 132, 199, 0.14)',
        statusInfoText: '#0369a1',
        statusNeutralBg: 'rgba(65, 88, 107, 0.14)',
        statusNeutralText: '#41586b',
      },
      dark: {
        rowSelectedBg: 'rgba(56, 189, 248, 0.14)',
        rowSelectedHoverBg: 'rgba(56, 189, 248, 0.22)',
        rowHoverBg: 'rgba(232, 244, 251, 0.05)',
        headerBg: 'rgba(11, 30, 44, 0.95)',
        groupBg: 'rgba(17, 43, 62, 0.8)',
        groupHoverBg: 'rgba(23, 55, 79, 0.9)',
        groupExpandedBg: 'rgba(56, 189, 248, 0.14)',
        sortColor: '#38bdf8',
        focusRing: 'rgba(56, 189, 248, 0.5)',
        focusRingOffset: 'rgba(8, 24, 38, 0.9)',
        resizeHandle: 'rgba(56, 189, 248, 0.4)',
        resizeHandleActive: '#38bdf8',
        borderSubtle: 'rgba(148, 226, 246, 0.07)',
        borderMedium: 'rgba(148, 226, 246, 0.12)',
        textPrimary: '#e8f4fb',
        textSecondary: '#a5c4d6',
        textMuted: '#5f7d91',
        statusSuccessBg: 'rgba(45, 212, 191, 0.16)',
        statusSuccessText: '#2dd4bf',
        statusWarningBg: 'rgba(250, 204, 21, 0.16)',
        statusWarningText: '#facc15',
        statusErrorBg: 'rgba(248, 113, 113, 0.16)',
        statusErrorText: '#f87171',
        statusInfoBg: 'rgba(56, 189, 248, 0.16)',
        statusInfoText: '#7dd3fc',
        statusNeutralBg: 'rgba(165, 196, 214, 0.16)',
        statusNeutralText: '#a5c4d6',
      },
    },
    effects: {
      // Mid-strength blur (12px) — deliberately below aurora's 16px.
      blur: 'backdrop-blur-md',
      shadow: 'shadow-[0_8px_32px_rgba(2,16,26,0.30)]',
      glow: 'hover:drop-shadow-[0_0_12px_rgba(56,189,248,0.30)]',
    },
  },
  silk: {
    name: 'silk',
    displayName: 'Silk',
    description: 'Warm champagne glass — soft, elegant, premium',
    typography: {
      displayFont: "'Crimson Pro', serif",
      bodyFont: "'Plus Jakarta Sans', sans-serif",
      headingWeight: 600,
      bodyWeight: 400,
      headingTracking: '0em',
      bodyTracking: '-0.01em',
    },
    defaultBackground: 'silk-flow',
    surfaceStyle: 'glass',
    experience: {
      density: 'spacious',
      surfaceStyle: 'glass',
      chromeGlassLevel: 'medium',
      shadowProfile: 'soft',
      motionProfile: 'default',
      typographyMood: 'neutral',
    },
    colors: {
      // Warm pastel / champagne family — the violet-on-ice palette moved
      // out; strong enough contrast that it never looks washed out.
      light: {
        primary: '#a83a63',
        secondary: '#8a6a3b',
        accent: '#b3593a',
        background: '#fdf9f4',
        surface: '#f9f1e8',
        border: '#e9d9c8',
        text: '#3d3129',
        textSecondary: '#6e5d4f',
      },
      dark: {
        primary: '#e8a1bd',
        secondary: '#d9bd8f',
        accent: '#e5aa85',
        background: '#171210',
        surface: '#231b16',
        border: '#3d3128',
        text: '#f7f1ea',
        textSecondary: '#cbb9a8',
      },
    },
    glass: {
      light: {
        background: 'rgba(255, 252, 248, 0.66)',
        border: 'rgba(255, 255, 255, 0.30)',
        opacity: 0.66,
        hoverBackground: 'rgba(255, 252, 248, 0.78)',
        hoverBorder: 'rgba(168, 58, 99, 0.22)',
        shadow: 'rgba(61, 49, 41, 0.14)',
        saturate: '140%',
        elevatedSaturate: '155%',
        innerShadow: 'inset 0 1px 0 rgba(255, 255, 255, 0.30)',
        noiseOpacity: 0.02,
      },
      dark: {
        // Warm smoked glass — champagne-tinted highlight, soft depth.
        background: 'rgba(34, 26, 21, 0.52)',
        border: 'rgba(255, 238, 220, 0.10)',
        opacity: 0.52,
        hoverBackground: 'rgba(44, 34, 27, 0.62)',
        hoverBorder: 'rgba(255, 238, 220, 0.18)',
        shadow: 'rgba(10, 7, 5, 0.40)',
        saturate: '145%',
        elevatedSaturate: '160%',
        innerShadow: 'inset 0 1px 0 rgba(255, 238, 220, 0.10)',
        noiseOpacity: 0.02,
      },
    },
    solid: {
      light: {
        background: '#f9f1e8',
        border: '#e9d9c8',
        hoverBackground: '#f4e9dc',
        hoverBorder: '#d9c3ab',
        shadow: 'rgba(61, 49, 41, 0.10)',
      },
      dark: {
        background: '#231b16',
        border: '#3d3128',
        hoverBackground: '#2b211b',
        hoverBorder: '#4f4034',
        shadow: 'rgba(10, 7, 5, 0.35)',
      },
    },
    card: {
      light: {
        background: 'rgba(255, 253, 250, 0.66)',
        border: 'rgba(138, 106, 59, 0.14)',
        hoverBackground: 'rgba(255, 253, 250, 0.78)',
        hoverBorder: 'rgba(168, 58, 99, 0.22)',
        footerBackground: 'rgba(61, 49, 41, 0.05)',
        footerBorder: 'rgba(138, 106, 59, 0.10)',
        mediaBackground: '#f6ede2',
        mediaPlaceholder: '#e9d9c8',
        mediaIcon: 'rgba(61,49,41,0.18)',
        badgeBackground: 'rgba(35,27,22,0.6)',
        badgeText: '#ffffff',
        selectedRing: 'var(--color-primary)',
      },
      dark: {
        background: 'rgba(30, 23, 19, 0.65)',
        border: 'rgba(255, 238, 220, 0.08)',
        hoverBackground: 'rgba(40, 31, 25, 0.75)',
        hoverBorder: 'rgba(255, 238, 220, 0.14)',
        footerBackground: 'rgba(10, 7, 5, 0.40)',
        footerBorder: 'rgba(255, 238, 220, 0.08)',
        mediaBackground: '#231b16',
        mediaPlaceholder: '#3d3128',
        mediaIcon: 'rgba(247,241,234,0.15)',
        badgeBackground: 'rgba(10,7,5,0.7)',
        badgeText: '#ffffff',
        selectedRing: 'var(--color-primary)',
      },
    },
    entity: {
      // Warm family: rose, champagne, terracotta, cream.
      light: {
        personGradientFrom: '#fce8ef',
        personGradientTo: '#f8d3e0',
        orgGradientFrom: '#f3ead9',
        orgGradientTo: '#ead9bc',
        locationGradientFrom: '#fbe6da',
        locationGradientTo: '#f5d2bc',
        interviewGradientFrom: '#f6ede2',
        interviewGradientTo: '#ecdcc6',
        defaultGradientFrom: '#fdf9f4',
        defaultGradientTo: '#f4e9dc',
      },
      dark: {
        personGradientFrom: '#5c2e42',
        personGradientTo: '#743a54',
        orgGradientFrom: '#4d3d24',
        orgGradientTo: '#61502f',
        locationGradientFrom: '#59331f',
        locationGradientTo: '#6f4227',
        interviewGradientFrom: '#4a3a2c',
        interviewGradientTo: '#5d4a38',
        defaultGradientFrom: '#231b16',
        defaultGradientTo: '#3d3128',
      },
    },
    panel: {
      light: {
        background: 'rgba(253, 249, 244, 0.95)',
        border: 'rgba(138, 106, 59, 0.14)',
        headerBackground: 'rgba(249, 241, 232, 0.97)',
        headerBorder: 'rgba(138, 106, 59, 0.10)',
        sectionBackground: 'rgba(255, 253, 250, 0.75)',
        sectionBorder: 'rgba(138, 106, 59, 0.07)',
        inputBackground: 'rgba(255, 253, 250, 0.80)',
        inputBorder: 'rgba(138, 106, 59, 0.12)',
      },
      dark: {
        background: 'rgba(21, 16, 13, 0.97)',
        border: 'rgba(255, 238, 220, 0.08)',
        headerBackground: 'rgba(21, 16, 13, 0.98)',
        headerBorder: 'rgba(255, 238, 220, 0.06)',
        sectionBackground: 'rgba(31, 24, 19, 0.90)',
        sectionBorder: 'rgba(255, 238, 220, 0.06)',
        inputBackground: 'rgba(31, 24, 19, 0.95)',
        inputBorder: 'rgba(255, 238, 220, 0.08)',
      },
    },
    dataTable: {
      light: {
        rowSelectedBg: 'rgba(168, 58, 99, 0.10)',
        rowSelectedHoverBg: 'rgba(168, 58, 99, 0.16)',
        rowHoverBg: 'rgba(61, 49, 41, 0.04)',
        headerBg: 'rgba(253, 249, 244, 0.95)',
        groupBg: 'rgba(249, 241, 232, 0.85)',
        groupHoverBg: 'rgba(233, 217, 200, 0.6)',
        groupExpandedBg: 'rgba(168, 58, 99, 0.10)',
        sortColor: '#a83a63',
        focusRing: 'rgba(168, 58, 99, 0.45)',
        focusRingOffset: 'rgba(255, 253, 250, 0.7)',
        resizeHandle: 'rgba(168, 58, 99, 0.35)',
        resizeHandleActive: '#a83a63',
        borderSubtle: 'rgba(61, 49, 41, 0.07)',
        borderMedium: 'rgba(61, 49, 41, 0.12)',
        textPrimary: '#3d3129',
        textSecondary: '#6e5d4f',
        textMuted: '#a5917d',
        statusSuccessBg: 'rgba(21, 128, 61, 0.13)',
        statusSuccessText: '#15803d',
        statusWarningBg: 'rgba(161, 98, 7, 0.14)',
        statusWarningText: '#a16207',
        statusErrorBg: 'rgba(190, 24, 93, 0.13)',
        statusErrorText: '#be185d',
        statusInfoBg: 'rgba(2, 132, 199, 0.13)',
        statusInfoText: '#0369a1',
        statusNeutralBg: 'rgba(110, 93, 79, 0.14)',
        statusNeutralText: '#6e5d4f',
      },
      dark: {
        rowSelectedBg: 'rgba(232, 161, 189, 0.15)',
        rowSelectedHoverBg: 'rgba(232, 161, 189, 0.22)',
        rowHoverBg: 'rgba(247, 241, 234, 0.05)',
        headerBg: 'rgba(27, 21, 17, 0.95)',
        groupBg: 'rgba(43, 33, 27, 0.85)',
        groupHoverBg: 'rgba(56, 44, 36, 0.9)',
        groupExpandedBg: 'rgba(232, 161, 189, 0.15)',
        sortColor: '#e8a1bd',
        focusRing: 'rgba(232, 161, 189, 0.5)',
        focusRingOffset: 'rgba(23, 18, 16, 0.9)',
        resizeHandle: 'rgba(232, 161, 189, 0.4)',
        resizeHandleActive: '#e8a1bd',
        borderSubtle: 'rgba(255, 238, 220, 0.05)',
        borderMedium: 'rgba(255, 238, 220, 0.10)',
        textPrimary: '#f7f1ea',
        textSecondary: '#cbb9a8',
        textMuted: '#8a7767',
        statusSuccessBg: 'rgba(74, 222, 128, 0.16)',
        statusSuccessText: '#4ade80',
        statusWarningBg: 'rgba(250, 204, 21, 0.16)',
        statusWarningText: '#facc15',
        statusErrorBg: 'rgba(248, 113, 113, 0.16)',
        statusErrorText: '#f87171',
        statusInfoBg: 'rgba(125, 211, 252, 0.16)',
        statusInfoText: '#7dd3fc',
        statusNeutralBg: 'rgba(203, 185, 168, 0.16)',
        statusNeutralText: '#cbb9a8',
      },
    },
    effects: {
      // xl authored, capped at the 16px legibility ceiling — softness comes
      // from the lighter warm fills; glow stays quiet.
      blur: 'backdrop-blur-xl',
      shadow: 'shadow-[0_8px_32px_rgba(10,7,5,0.22)]',
      glow: 'hover:drop-shadow-[0_0_14px_rgba(232,161,189,0.30)]',
    },
  },

  // Community + glassmorphism additions — authored in themes-new.ts
  ...newThemes,
};
