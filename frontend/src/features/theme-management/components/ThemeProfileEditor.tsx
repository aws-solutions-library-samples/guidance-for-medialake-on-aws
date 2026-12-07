/**
 * ThemeProfileEditor — inline custom profile editor.
 *
 * Opens below the gallery, replacing gallery content.
 * Shows name, base theme, preset grids, mode toggles, and action buttons.
 */

import { useState, useCallback, useEffect, useMemo } from 'react';
import { ArrowLeft } from 'lucide-react';
import { Button, Input } from '@/config/design-system';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import {
  useThemeActions,
  useColorMode,
  useReduceEffects,
  builtInThemes,
} from '@/stores/themeStore';
import type { BuiltInThemeId, CustomThemeProfile } from '@/config/theme-types';
import { validateTokenOverrideKeys, effectiveSurfaceTier } from '@/config/theme-resolver';
import { COLOR_SCHEMA_MAP, ACCENT_PAIR_MAP } from '@/config/theme-presets';
import { useThemePreview } from '../hooks/useThemePreview';
import { ColorSchemaGrid } from './ColorSchemaGrid';
import { BackgroundPresetGrid } from './BackgroundPresetGrid';
import { AccentPairSelector } from './AccentPairSelector';
import { ModeToggles } from './ModeToggles';
import { clsx } from 'clsx';

interface ThemeProfileEditorProps {
  /** Existing profile to edit, or null for new */
  profile: CustomThemeProfile | null;
  /** Base theme ID for new profiles */
  baseThemeId: BuiltInThemeId;
  onClose: () => void;
}

interface EditorState {
  name: string;
  /** Editor-only preset selection — folded into tokenOverrides on save */
  colorSchemaId: string;
  backgroundPresetId: string;
  /** Editor-only preset selection — folded into tokenOverrides on save */
  accentPairId: string;
  colorMode: 'light' | 'dark';
}

/** The palette keys the preset tabs manage. */
const PRESET_MANAGED_KEYS = ['--color-primary', '--color-secondary', '--color-accent'];

/**
 * Fold the editor-only preset selections into explicit token overrides.
 * Schema sets primary/secondary/accent; an accent pair then overrides
 * primary (+ accent with its complement).
 */
function presetsToTokenOverrides(
  colorSchemaId: string,
  accentPairId: string
): Record<string, string> {
  const overrides: Record<string, string> = {};

  const schema = COLOR_SCHEMA_MAP.get(colorSchemaId);
  if (schema && schema.id !== 'default' && schema.colors.primary) {
    overrides['--color-primary'] = schema.colors.primary;
    overrides['--color-secondary'] = schema.colors.secondary;
    overrides['--color-accent'] = schema.colors.accent;
  }

  const accentPair = accentPairId ? ACCENT_PAIR_MAP.get(accentPairId) : undefined;
  if (accentPair) {
    overrides['--color-primary'] = accentPair.primary;
    overrides['--color-accent'] = accentPair.complement;
  }

  return overrides;
}

export function ThemeProfileEditor({ profile, baseThemeId, onClose }: ThemeProfileEditorProps) {
  const { t } = useI18n('settings');
  const storeColorMode = useColorMode();
  const reduceEffects = useReduceEffects();
  const actions = useThemeActions();
  const { preview, revert } = useThemePreview();

  const isEditing = profile !== null;
  const effectiveBaseId = profile?.baseThemeId ?? baseThemeId;
  // Resolved surface tier of the base theme under the current
  // reduce-effects setting — drives background preset compatibility.
  const baseSurfaceTier = builtInThemes[effectiveBaseId]
    ? effectiveSurfaceTier(builtInThemes[effectiveBaseId], reduceEffects)
    : 'glass';

  const [saveError, setSaveError] = useState<string | null>(null);

  const [state, setState] = useState<EditorState>(() => ({
    name: profile?.name ?? `${builtInThemes[effectiveBaseId]?.displayName ?? 'Aurora'} Copy`,
    // Presets can't be reverse-mapped from stored overrides; the grids start
    // neutral and existing non-palette overrides are carried through.
    colorSchemaId: 'default',
    backgroundPresetId:
      profile?.backgroundPresetId ??
      builtInThemes[effectiveBaseId]?.defaultBackground ??
      'aurora-gradient',
    accentPairId: '',
    colorMode: profile?.colorMode ?? storeColorMode,
  }));

  // Existing overrides minus the preset-managed palette keys (those are
  // re-derived from the grids); presets layer on top.
  const carriedOverrides = useMemo(() => {
    const carried: Record<string, string> = {};
    for (const [key, value] of Object.entries(profile?.tokenOverrides ?? {})) {
      if (!PRESET_MANAGED_KEYS.includes(key)) carried[key] = value;
    }
    return carried;
  }, [profile]);

  /** Editor-only presets → explicit token overrides (spec step 2). */
  const buildTokenOverrides = useCallback(
    (s: EditorState): Record<string, string> => ({
      ...carriedOverrides,
      ...presetsToTokenOverrides(s.colorSchemaId, s.accentPairId),
    }),
    [carriedOverrides]
  );

  // Live preview on every state change
  useEffect(() => {
    const tempProfile: CustomThemeProfile = {
      id: profile?.id ?? 'editor-preview',
      name: state.name,
      baseThemeId: effectiveBaseId,
      backgroundPresetId: state.backgroundPresetId,
      colorMode: state.colorMode,
      tokenOverrides: buildTokenOverrides(state),
      isFavorite: false,
      lastUsedAt: new Date().toISOString(),
      createdAt: profile?.createdAt ?? new Date().toISOString(),
      updatedAt: new Date().toISOString(),
    };

    preview({ tier: 'custom', profile: tempProfile }, state.colorMode, reduceEffects);
  }, [state, effectiveBaseId, profile, preview, buildTokenOverrides, reduceEffects]);

  // Revert on unmount
  useEffect(() => {
    return () => revert();
  }, [revert]);

  const handleSave = useCallback(() => {
    if (!state.name.trim()) return;
    setSaveError(null);

    const tokenOverrides = buildTokenOverrides(state);
    // Guard rail: the structured controls can only produce known keys, but
    // block save outright if anything unknown slipped in.
    const { unknownKeys } = validateTokenOverrideKeys(tokenOverrides);
    if (unknownKeys.length > 0) {
      logger.warn('[ThemeProfileEditor] Blocking save: unknown theme token keys', { unknownKeys });
      setSaveError(t('THEME_EDITOR.UNKNOWN_TOKEN_KEYS', { keys: unknownKeys.join(', ') }));
      return;
    }

    if (isEditing && profile) {
      actions.updateProfile(profile.id, {
        name: state.name,
        backgroundPresetId: state.backgroundPresetId,
        colorMode: state.colorMode,
        tokenOverrides,
      });
    } else {
      const newProfile = actions.createProfile(state.name, effectiveBaseId);
      actions.updateProfile(newProfile.id, {
        backgroundPresetId: state.backgroundPresetId,
        colorMode: state.colorMode,
        tokenOverrides,
      });
    }
    revert();
    onClose();
  }, [
    state,
    isEditing,
    profile,
    effectiveBaseId,
    actions,
    revert,
    onClose,
    buildTokenOverrides,
    t,
  ]);

  const handleReset = useCallback(() => {
    const base = builtInThemes[effectiveBaseId];
    setState((prev) => ({
      ...prev,
      colorSchemaId: 'default',
      backgroundPresetId: base?.defaultBackground ?? 'aurora-gradient',
      accentPairId: '',
    }));
  }, [effectiveBaseId]);

  const handleDelete = useCallback(() => {
    if (profile) {
      actions.deleteProfile(profile.id);
      revert();
      onClose();
    }
  }, [profile, actions, revert, onClose]);

  return (
    <div className={clsx(surfaceClasses('panel'), 'p-6 space-y-6')}>
      {/* Header */}
      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={() => {
            revert();
            onClose();
          }}
          className="text-text-secondary hover:text-text transition-colors"
          aria-label={t('THEME_EDITOR.BACK_TO_GALLERY')}
        >
          <ArrowLeft className="w-5 h-5" />
        </button>
        <h2 className="text-lg font-semibold text-text">
          {isEditing
            ? t('THEME_EDITOR.EDIT_THEME', { name: profile.name })
            : t('THEME_EDITOR.CREATE_THEME')}
        </h2>
      </div>

      {/* Name */}
      <div>
        <Input
          label={t('THEME_EDITOR.NAME')}
          value={state.name}
          onChange={(v) => setState((s) => ({ ...s, name: v }))}
          placeholder={t('THEME_EDITOR.NAME_PLACEHOLDER')}
        />
        <p className="text-xs text-text-secondary mt-1">
          {t('THEME_EDITOR.BASE_THEME')}: {builtInThemes[effectiveBaseId]?.displayName}
        </p>
      </div>

      {/* Color Schema */}
      <div>
        <h3 className="text-sm font-medium text-text mb-2">{t('THEME_EDITOR.COLOR_SCHEMA')}</h3>
        <ColorSchemaGrid
          selectedId={state.colorSchemaId}
          onSelect={(id) => setState((s) => ({ ...s, colorSchemaId: id }))}
        />
      </div>

      {/* Background */}
      <div>
        <h3 className="text-sm font-medium text-text mb-2">{t('THEME_EDITOR.BACKGROUND')}</h3>
        <BackgroundPresetGrid
          selectedId={state.backgroundPresetId}
          onSelect={(id) => setState((s) => ({ ...s, backgroundPresetId: id }))}
          surfaceTier={baseSurfaceTier}
        />
      </div>

      {/* Accent Pair */}
      <div>
        <h3 className="text-sm font-medium text-text mb-2">
          {t('THEME_EDITOR.ACCENT_PAIR')}{' '}
          <span className="text-text-secondary font-normal">
            ({t('THEME_EDITOR.ACCENT_PAIR_OPTIONAL')})
          </span>
        </h3>
        <AccentPairSelector
          selectedId={state.accentPairId}
          onSelect={(id) => setState((s) => ({ ...s, accentPairId: id }))}
        />
      </div>

      {/* Mode Preferences */}
      <div>
        <h3 className="text-sm font-medium text-text mb-2">{t('THEME_EDITOR.MODE_PREFERENCES')}</h3>
        <ModeToggles
          colorMode={state.colorMode}
          onColorModeChange={(m) => setState((s) => ({ ...s, colorMode: m }))}
        />
      </div>

      {/* Actions */}
      {saveError && (
        <p role="alert" className="text-sm text-status-error-text">
          {saveError}
        </p>
      )}
      <div className="flex items-center gap-3 pt-2 border-t border-[var(--surface-border)]">
        <Button variant="primary" onPress={handleSave} isDisabled={!state.name.trim()}>
          {t('THEME_EDITOR.SAVE')}
        </Button>
        <Button variant="secondary" onPress={handleReset}>
          {t('THEME_EDITOR.RESET_TO_BASE')}
        </Button>
        <div className="flex-1" />
        {isEditing && (
          <Button variant="danger" onPress={handleDelete}>
            {t('ACTIONS.DELETE')}
          </Button>
        )}
      </div>
    </div>
  );
}
