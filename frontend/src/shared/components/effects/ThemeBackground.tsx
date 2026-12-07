import React, { lazy, Suspense } from 'react';
import { ThemeName } from '@/config/themes';
import { useActiveThemeId, useEffectiveTheme } from '@/stores/themeStore';
import { BACKGROUND_PRESETS } from '@/config/theme-presets';

// Lazy load animated background components for better performance
const AuroraBackground = lazy(() =>
  import('./AuroraBackground').then((m) => ({ default: m.AuroraBackground }))
);
const NeonBackground = lazy(() =>
  import('./NeonBackground').then((m) => ({ default: m.NeonBackground }))
);
const WavesBackground = lazy(() =>
  import('./WavesBackground').then((m) => ({ default: m.WavesBackground }))
);
const SilkBackground = lazy(() =>
  import('./SilkBackground').then((m) => ({ default: m.SilkBackground }))
);

export interface ThemeBackgroundProps {
  /** Override the theme from context */
  theme?: ThemeName;
  /** Additional CSS classes */
  className?: string;
}

/**
 * Animated background components, keyed by BackgroundPreset id (presets with
 * `type: 'animated'`). Only the premium glass themes ship background art:
 * aurora, waves, silk, and (restrained) neon.
 */
const ANIMATED_PRESET_COMPONENTS: Record<string, React.LazyExoticComponent<React.ComponentType>> = {
  'aurora-gradient': AuroraBackground,
  'neon-city': NeonBackground,
  'ocean-waves': WavesBackground,
  'silk-flow': SilkBackground,
};

/**
 * Explicit authored background per built-in theme — used when rendering a
 * preview of a specific theme via the `theme` prop (the live path resolves
 * from the active ResolvedTheme's backgroundPresetId instead).
 *
 * classic/brutalist/nord: flat. slate: quiet atmospheric washes.
 * mist: soft morning-mist veil. frost/obsidian: subtle gradient washes.
 * catppuccin/tokyo-night/dracula: restrained gradient mesh.
 */
const THEME_DEFAULT_PRESET: Record<ThemeName, string> = {
  classic: 'auto-solid',
  slate: 'slate-atmosphere',
  mist: 'mist-veil',
  aurora: 'aurora-gradient',
  frost: 'gradient-mesh',
  obsidian: 'deep-space',
  neon: 'neon-city',
  waves: 'ocean-waves',
  silk: 'silk-flow',
  brutalist: 'auto-solid',
  catppuccin: 'gradient-mesh',
  'tokyo-night': 'deep-space',
  dracula: 'gradient-mesh',
  nord: 'auto-solid',
};

/** Flat theme-background div — the non-animated, non-gradient path. */
function FlatBackground({ testId }: { testId: string }) {
  return <div className="fixed inset-0 -z-10 bg-[var(--color-background)]" data-testid={testId} />;
}

/**
 * ThemeBackground — renders the background treatment for the active theme.
 *
 * Resolution order (background-independence prep):
 * 1. The RESOLVED theme's `backgroundPresetId` (custom/admin themes honor
 *    their authored preset; built-ins carry explicit authored defaults).
 * 2. The preset's type decides the rendering: animated component, CSS
 *    gradient wash, or flat `--color-background`.
 * 3. Solid-resolved sessions (solid-first themes, reduce-effects) always
 *    render flat — glass art behind opaque surfaces is wasted motion.
 */
export function ThemeBackground({ theme, className }: ThemeBackgroundProps) {
  const activeThemeId = useActiveThemeId();
  const effectiveTheme = useEffectiveTheme();

  // Use provided theme or fall back to store theme
  const activeTheme = theme || (activeThemeId as ThemeName);
  const isPreviewingOtherTheme = Boolean(theme) && theme !== activeThemeId;
  const testId = `theme-background-${activeTheme}`;

  // Resolve the preset id: explicit preview prop → authored default for
  // that theme; live path → the resolved theme's backgroundPresetId.
  const presetId = isPreviewingOtherTheme
    ? (THEME_DEFAULT_PRESET[activeTheme] ?? 'auto-solid')
    : (effectiveTheme?.backgroundPresetId ?? THEME_DEFAULT_PRESET[activeTheme] ?? 'auto-solid');

  // Solid-resolved sessions render flat regardless of the preset.
  const surfaceTier = isPreviewingOtherTheme ? 'glass' : (effectiveTheme?.visualMode ?? 'glass');
  if (surfaceTier === 'solid') {
    return <FlatBackground testId={testId} />;
  }

  const preset = BACKGROUND_PRESETS.find((p) => p.id === presetId);

  // Animated presets — premium glass art.
  const AnimatedComponent = ANIMATED_PRESET_COMPONENTS[presetId];
  if (AnimatedComponent && preset?.type === 'animated') {
    return (
      <Suspense fallback={<div className="fixed inset-0 bg-background" />}>
        <div className={className} data-testid={testId}>
          <AnimatedComponent />
        </div>
      </Suspense>
    );
  }

  // Gradient presets — restrained CSS washes layered over the theme
  // background color (frost's mesh, obsidian's deep space).
  if (preset?.type === 'gradient' && preset.value) {
    return (
      <div className="fixed inset-0 -z-10 bg-[var(--color-background)]" data-testid={testId}>
        <div className="absolute inset-0" style={{ background: preset.value }} />
      </div>
    );
  }

  // Solid/unknown presets — flat background.
  return <FlatBackground testId={testId} />;
}

/**
 * Get the animated background component for a specific theme without
 * rendering. Useful for Storybook or testing.
 */
export function getBackgroundComponent(theme: ThemeName) {
  return ANIMATED_PRESET_COMPONENTS[THEME_DEFAULT_PRESET[theme]] ?? null;
}

export default ThemeBackground;
