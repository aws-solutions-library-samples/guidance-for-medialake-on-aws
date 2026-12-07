/**
 * AdminThemeEditor — full theme editor with color pickers, glassmorphism
 * sliders, typography controls, and live preview.
 *
 * Manages an internal `AdminEditorState` that is serialized to flat
 * `tokenOverrides` on save. Uses `useThemePreview` with 50ms debounce
 * for real-time preview updates.
 */

import { useState, useCallback, useEffect, useRef, useMemo } from 'react';
import { useI18n } from '@/i18n';
import {
  Surface,
  Button,
  Dialog,
  Select,
  SelectItem,
  Slider,
  Switch,
  Input,
  ignoreCleared,
} from '@/shared/components/ui/primitives';
import { ThemeLivePreview } from './ThemeLivePreview';
import { logger } from '@/utils/logger';
import { resolveTheme, validateTokenOverrideKeys } from '@/config/theme-resolver';
import { builtInThemes, useColorMode, useReduceEffects } from '@/stores/themeStore';
import { useThemePreview } from '../hooks/useThemePreview';
import {
  serializeToTokenOverrides,
  deserializeFromTokenOverrides,
  getBaseColors,
  getBaseGlass,
  getBaseTypography,
} from '../utils/admin-serializer';
import type { AdminEditorState } from '../utils/admin-serializer';
import type { AdminTheme, BuiltInThemeId, ResolvedTheme } from '@/config/theme-types';
import { BUILT_IN_THEME_IDS } from '@/config/theme-types';
import { useCreateAdminTheme, useUpdateAdminTheme, validateTokenOverrides } from '../api';

// Types

export interface AdminThemeEditorProps {
  /** undefined = create new, string = edit existing */
  themeId?: string;
  /** Existing admin theme data when editing */
  adminTheme?: AdminTheme;
  /** Called with serialized tokenOverrides + metadata on save */
  onSave?: (data: {
    name: string;
    description: string;
    baseThemeId: string;
    tokenOverrides: Record<string, string>;
    isPublished: boolean;
  }) => void;
}

// Helpers

const FONT_OPTIONS = [
  { id: 'Inter, sans-serif', label: 'Inter' },
  { id: 'system-ui, sans-serif', label: 'System UI' },
  { id: "'DM Sans', sans-serif", label: 'DM Sans' },
  { id: "'Space Grotesk', sans-serif", label: 'Space Grotesk' },
  // JetBrains Mono / Fira Code were removed: neither is loaded (no
  // @font-face, not in the index.html Google Fonts link), so selecting
  // them silently fell back to the system monospace font. Re-add only
  // together with a corresponding font load.
];

const WEIGHT_OPTIONS = [
  { id: '300', label: '300' },
  { id: '400', label: '400' },
  { id: '500', label: '500' },
  { id: '600', label: '600' },
  { id: '700', label: '700' },
  { id: '800', label: '800' },
];

const COLOR_FIELDS = [
  'primary',
  'secondary',
  'accent',
  'background',
  'surface',
  'border',
  'text',
  'textSecondary',
] as const;

type ColorField = (typeof COLOR_FIELDS)[number];

const COLOR_I18N_MAP: Record<ColorField, string> = {
  primary: 'ADMIN_THEME_EDITOR.COLOR_PRIMARY',
  secondary: 'ADMIN_THEME_EDITOR.COLOR_SECONDARY',
  accent: 'ADMIN_THEME_EDITOR.COLOR_ACCENT',
  background: 'ADMIN_THEME_EDITOR.COLOR_BACKGROUND',
  surface: 'ADMIN_THEME_EDITOR.COLOR_SURFACE',
  border: 'ADMIN_THEME_EDITOR.COLOR_BORDER',
  text: 'ADMIN_THEME_EDITOR.COLOR_TEXT',
  textSecondary: 'ADMIN_THEME_EDITOR.COLOR_TEXT_SECONDARY',
};

function createDefaultEditorState(baseThemeId: BuiltInThemeId = 'aurora'): AdminEditorState {
  const base = builtInThemes[baseThemeId];
  return {
    name: '',
    description: '',
    baseThemeId,
    backgroundPresetId: base.defaultBackground,
    colors: { ...getBaseColors(base, 'dark') },
    glass: { ...getBaseGlass(base, 'dark') },
    typography: { ...getBaseTypography(base) },
    tokenOverrides: {},
  };
}

// AdminThemeEditor

export function AdminThemeEditor({ themeId, adminTheme, onSave }: AdminThemeEditorProps) {
  const { t } = useI18n('settings');
  const colorMode = useColorMode();
  const reduceEffects = useReduceEffects();
  const { preview, revert } = useThemePreview();
  const [showBaseChangeDialog, setShowBaseChangeDialog] = useState(false);
  const [pendingBaseThemeId, setPendingBaseThemeId] = useState<BuiltInThemeId | null>(null);
  const [isSaving, setIsSaving] = useState(false);

  // API hooks for direct persistence when no onSave callback is provided
  const createThemeMutation = useCreateAdminTheme();
  const updateThemeMutation = useUpdateAdminTheme();

  // Initialize editor state
  const [editorState, setEditorState] = useState<AdminEditorState>(() => {
    if (adminTheme) {
      const base = builtInThemes[adminTheme.baseThemeId] ?? builtInThemes.aurora;
      const state = deserializeFromTokenOverrides(adminTheme.tokenOverrides, base, colorMode);
      return {
        ...state,
        name: adminTheme.name,
        description: '',
        baseThemeId: adminTheme.baseThemeId,
        backgroundPresetId: adminTheme.backgroundPresetId,
      };
    }
    return createDefaultEditorState('aurora');
  });

  const [isPublished, setIsPublished] = useState(adminTheme?.isPublished ?? false);
  const [saveError, setSaveError] = useState<string | null>(null);

  // Resolve theme for live preview
  const resolvedTheme = useMemo<ResolvedTheme>(() => {
    const base = builtInThemes[editorState.baseThemeId as BuiltInThemeId] ?? builtInThemes.aurora;
    const tokenOverrides = serializeToTokenOverrides(editorState, base, colorMode);
    const fakeAdminTheme: AdminTheme = {
      id: themeId ?? 'preview',
      tenantId: '',
      name: editorState.name || t('ADMIN_THEME_EDITOR.TITLE_CREATE'),
      baseThemeId: editorState.baseThemeId as BuiltInThemeId,
      backgroundPresetId: editorState.backgroundPresetId,
      tokenOverrides,
      typography: editorState.typography,
      isPublished: false,
      isDefault: false,
      createdBy: '',
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
    };
    return resolveTheme(
      { tier: 'admin', adminTheme: fakeAdminTheme, builtInThemes },
      colorMode,
      reduceEffects
    );
  }, [editorState, colorMode, reduceEffects, themeId, t]);

  // Debounced live preview via useThemePreview
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => {
      const base = builtInThemes[editorState.baseThemeId as BuiltInThemeId] ?? builtInThemes.aurora;
      const tokenOverrides = serializeToTokenOverrides(editorState, base, colorMode);
      const fakeAdminTheme: AdminTheme = {
        id: themeId ?? 'preview',
        tenantId: '',
        name: editorState.name,
        baseThemeId: editorState.baseThemeId as BuiltInThemeId,
        backgroundPresetId: editorState.backgroundPresetId,
        tokenOverrides,
        typography: editorState.typography,
        isPublished: false,
        isDefault: false,
        createdBy: '',
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
      };
      preview({ tier: 'admin', adminTheme: fakeAdminTheme }, colorMode, reduceEffects);
    }, 50);
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, [editorState, colorMode, reduceEffects, preview, themeId]);

  // Revert preview on unmount
  useEffect(() => {
    return () => revert();
  }, [revert]);

  const updateColor = useCallback((field: ColorField, value: string) => {
    setEditorState((prev) => ({
      ...prev,
      colors: { ...prev.colors, [field]: value },
    }));
  }, []);

  const updateGlass = useCallback((field: keyof AdminEditorState['glass'], value: number) => {
    setEditorState((prev) => ({
      ...prev,
      glass: { ...prev.glass, [field]: value },
    }));
  }, []);

  const updateTypography = useCallback(
    (field: keyof AdminEditorState['typography'], value: string | number) => {
      setEditorState((prev) => ({
        ...prev,
        typography: { ...prev.typography, [field]: value },
      }));
    },
    []
  );

  const handleBaseThemeChangeRequest = useCallback((newBaseId: string) => {
    setPendingBaseThemeId(newBaseId as BuiltInThemeId);
    setShowBaseChangeDialog(true);
  }, []);

  const confirmBaseThemeChange = useCallback(() => {
    if (!pendingBaseThemeId) return;
    const base = builtInThemes[pendingBaseThemeId];
    if (!base) return;
    setEditorState((prev) => ({
      ...prev,
      baseThemeId: pendingBaseThemeId,
      colors: { ...getBaseColors(base, colorMode) },
      glass: { ...getBaseGlass(base, colorMode) },
      typography: { ...getBaseTypography(base) },
      backgroundPresetId: base.defaultBackground,
      tokenOverrides: {},
    }));
    setShowBaseChangeDialog(false);
    setPendingBaseThemeId(null);
  }, [pendingBaseThemeId, colorMode]);

  const cancelBaseThemeChange = useCallback(() => {
    setShowBaseChangeDialog(false);
    setPendingBaseThemeId(null);
  }, []);

  const handleSave = useCallback(async () => {
    setIsSaving(true);
    setSaveError(null);
    try {
      const base = builtInThemes[editorState.baseThemeId as BuiltInThemeId] ?? builtInThemes.aurora;
      const tokenOverrides = serializeToTokenOverrides(editorState, base, colorMode);

      // Validate tokenOverride VALUES. Malformed values (e.g. containing
      // `;` or `url(...)`) BLOCK save — they would be persisted org-wide
      // and injected into document styles without any runtime sanitization.
      const invalidKeys = validateTokenOverrides(tokenOverrides);
      if (invalidKeys.length > 0) {
        logger.warn('[AdminThemeEditor] Blocking save: invalid tokenOverrides values', {
          invalidKeys,
        });
        setSaveError(
          t('ADMIN_THEME_EDITOR.INVALID_TOKEN_VALUES', { keys: invalidKeys.join(', ') })
        );
        return;
      }

      // Validate tokenOverride KEYS against the theme token registry. Unknown
      // keys BLOCK save — they would be persisted and read by nothing (the
      // token-drift bug class, e.g. --panel-bg vs --panel-background).
      const { unknownKeys } = validateTokenOverrideKeys(tokenOverrides);
      if (unknownKeys.length > 0) {
        logger.warn('[AdminThemeEditor] Blocking save: unknown theme token keys', {
          unknownKeys,
        });
        setSaveError(t('ADMIN_THEME_EDITOR.UNKNOWN_TOKEN_KEYS', { keys: unknownKeys.join(', ') }));
        return;
      }

      // If parent provides onSave, delegate to it
      if (onSave) {
        onSave({
          name: editorState.name,
          description: editorState.description,
          baseThemeId: editorState.baseThemeId,
          tokenOverrides,
          isPublished,
        });
        return;
      }

      // Otherwise, persist directly via Config Service API
      const payload = {
        name: editorState.name,
        baseThemeId: editorState.baseThemeId,
        backgroundPresetId: editorState.backgroundPresetId,
        tokenOverrides,
        typography: editorState.typography,
        isPublished,
      };

      if (themeId) {
        updateThemeMutation.mutate({ id: themeId, data: payload });
      } else {
        createThemeMutation.mutate(payload);
      }
    } finally {
      setIsSaving(false);
    }
  }, [
    onSave,
    editorState,
    colorMode,
    isPublished,
    themeId,
    createThemeMutation,
    updateThemeMutation,
    t,
  ]);

  const baseThemeItems = useMemo(
    () => BUILT_IN_THEME_IDS.map((id) => ({ id, label: id.charAt(0).toUpperCase() + id.slice(1) })),
    []
  );

  return (
    <div className="space-y-6">
      {/* Header */}
      <h2 className="text-xl font-semibold text-[var(--color-text)]">
        {themeId ? t('ADMIN_THEME_EDITOR.TITLE_EDIT') : t('ADMIN_THEME_EDITOR.TITLE_CREATE')}
      </h2>

      <div className="grid grid-cols-1 xl:grid-cols-[1fr_380px] gap-6">
        {/* Left column: Editor controls */}
        <div className="space-y-6">
          {/* Identity */}
          <Surface variant="card">
            <div className="p-4 space-y-4">
              <Input
                label={t('ADMIN_THEME_EDITOR.NAME_LABEL')}
                placeholder={t('ADMIN_THEME_EDITOR.NAME_PLACEHOLDER')}
                value={editorState.name}
                onChange={(v) => setEditorState((prev) => ({ ...prev, name: v }))}
              />
              <Input
                label={t('ADMIN_THEME_EDITOR.DESCRIPTION_LABEL')}
                placeholder={t('ADMIN_THEME_EDITOR.DESCRIPTION_PLACEHOLDER')}
                value={editorState.description}
                onChange={(v) => setEditorState((prev) => ({ ...prev, description: v }))}
              />
            </div>
          </Surface>

          {/* Base Theme Selector */}
          <Surface variant="card">
            <div className="p-4">
              <h3 className="text-sm font-semibold text-[var(--color-text)] mb-3">
                {t('ADMIN_THEME_EDITOR.SECTION_BASE_THEME')}
              </h3>
              <Select
                label={t('ADMIN_THEME_EDITOR.BASE_THEME_LABEL')}
                items={baseThemeItems}
                selectedKey={editorState.baseThemeId}
                onSelectionChange={ignoreCleared(handleBaseThemeChangeRequest)}
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>
            </div>
          </Surface>

          {/* Semantic Colors */}
          <Surface variant="card">
            <div className="p-4">
              <h3 className="text-sm font-semibold text-[var(--color-text)] mb-3">
                {t('ADMIN_THEME_EDITOR.SECTION_COLORS')}
              </h3>
              <div className="grid grid-cols-2 gap-3">
                {COLOR_FIELDS.map((field) => (
                  <ColorPickerField
                    key={field}
                    label={t(COLOR_I18N_MAP[field])}
                    value={editorState.colors[field]}
                    onChange={(v) => updateColor(field, v)}
                  />
                ))}
              </div>
            </div>
          </Surface>

          {/* Glassmorphism Sliders */}
          <Surface variant="card">
            <div className="p-4 space-y-4">
              <h3 className="text-sm font-semibold text-[var(--color-text)] mb-1">
                {t('ADMIN_THEME_EDITOR.SECTION_GLASS')}
              </h3>
              <Slider
                label={t('ADMIN_THEME_EDITOR.GLASS_BLUR')}
                minValue={0}
                maxValue={30}
                step={1}
                value={editorState.glass.blur}
                onChange={(v) => updateGlass('blur', v as number)}
              />
              <Slider
                label={t('ADMIN_THEME_EDITOR.GLASS_SATURATION')}
                minValue={100}
                maxValue={300}
                step={5}
                value={editorState.glass.saturation}
                onChange={(v) => updateGlass('saturation', v as number)}
              />
              <Slider
                label={t('ADMIN_THEME_EDITOR.GLASS_NOISE_OPACITY')}
                minValue={0}
                maxValue={0.1}
                step={0.005}
                value={editorState.glass.noiseOpacity}
                onChange={(v) => updateGlass('noiseOpacity', v as number)}
              />
              <Slider
                label={t('ADMIN_THEME_EDITOR.GLASS_OPACITY')}
                minValue={0}
                maxValue={1}
                step={0.01}
                value={editorState.glass.opacity}
                onChange={(v) => updateGlass('opacity', v as number)}
              />
            </div>
          </Surface>

          {/* Typography */}
          <Surface variant="card">
            <div className="p-4 space-y-4">
              <h3 className="text-sm font-semibold text-[var(--color-text)] mb-1">
                {t('ADMIN_THEME_EDITOR.SECTION_TYPOGRAPHY')}
              </h3>
              <Select
                label={t('ADMIN_THEME_EDITOR.TYPO_DISPLAY_FONT')}
                items={FONT_OPTIONS}
                selectedKey={editorState.typography.displayFont}
                onSelectionChange={ignoreCleared((v) => updateTypography('displayFont', v))}
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>
              <Select
                label={t('ADMIN_THEME_EDITOR.TYPO_BODY_FONT')}
                items={FONT_OPTIONS}
                selectedKey={editorState.typography.bodyFont}
                onSelectionChange={ignoreCleared((v) => updateTypography('bodyFont', v))}
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>
              <Select
                label={t('ADMIN_THEME_EDITOR.TYPO_HEADING_WEIGHT')}
                items={WEIGHT_OPTIONS}
                selectedKey={String(editorState.typography.headingWeight)}
                onSelectionChange={ignoreCleared((v) =>
                  updateTypography('headingWeight', Number(v))
                )}
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>
              <Select
                label={t('ADMIN_THEME_EDITOR.TYPO_BODY_WEIGHT')}
                items={WEIGHT_OPTIONS}
                selectedKey={String(editorState.typography.bodyWeight)}
                onSelectionChange={ignoreCleared((v) => updateTypography('bodyWeight', Number(v)))}
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>
            </div>
          </Surface>

          {/* Publishing */}
          <Surface variant="card">
            <div className="p-4 space-y-4">
              <h3 className="text-sm font-semibold text-[var(--color-text)] mb-1">
                {t('ADMIN_THEME_EDITOR.SECTION_PUBLISHING')}
              </h3>
              <div className="flex items-center justify-between">
                <div>
                  <div className="text-sm font-medium text-[var(--color-text)]">
                    {t('ADMIN_THEME_EDITOR.PUBLISH_LABEL')}
                  </div>
                  <div className="text-xs text-[var(--color-text-secondary)]">
                    {t('ADMIN_THEME_EDITOR.PUBLISH_DESC')}
                  </div>
                </div>
                <Switch
                  isSelected={isPublished}
                  onChange={setIsPublished}
                  aria-label={t('ADMIN_THEME_EDITOR.PUBLISH_LABEL')}
                />
              </div>
            </div>
          </Surface>

          {/* Save Button */}
          {saveError && (
            <p role="alert" className="text-sm text-status-error-text">
              {saveError}
            </p>
          )}
          <Button
            variant="primary"
            onPress={handleSave}
            isDisabled={isSaving || !editorState.name.trim()}
          >
            {isSaving ? t('ADMIN_THEME_EDITOR.SAVING') : t('ADMIN_THEME_EDITOR.SAVE')}
          </Button>
        </div>

        {/* Right column: Live Preview */}
        <div className="space-y-3">
          <h3 className="text-sm font-semibold text-[var(--color-text)]">
            {t('ADMIN_THEME_EDITOR.SECTION_PREVIEW')}
          </h3>
          <div className="sticky top-4">
            <ThemeLivePreview resolvedTheme={resolvedTheme} />
          </div>
        </div>
      </div>

      {/* Base theme change confirmation dialog */}
      <Dialog isOpen={showBaseChangeDialog} onClose={cancelBaseThemeChange} size="sm">
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t('ADMIN_THEME_EDITOR.BASE_THEME_CHANGE_TITLE')}
        </h2>
        <p className="mt-2 text-[var(--color-text-secondary)] text-sm">
          {t('ADMIN_THEME_EDITOR.BASE_THEME_CHANGE_MESSAGE')}
        </p>
        <div className="flex justify-end gap-2 pt-4">
          <Button variant="ghost" onPress={cancelBaseThemeChange}>
            {t('ADMIN_THEME_EDITOR.BASE_THEME_CHANGE_CANCEL')}
          </Button>
          <Button variant="primary" onPress={confirmBaseThemeChange}>
            {t('ADMIN_THEME_EDITOR.BASE_THEME_CHANGE_CONFIRM')}
          </Button>
        </div>
      </Dialog>
    </div>
  );
}

// ColorPickerField — native color input with label

function ColorPickerField({
  label,
  value,
  onChange,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <div className="flex items-center gap-2">
      <input
        type="color"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="h-8 w-8 rounded-md border border-[var(--surface-border)] cursor-pointer bg-transparent p-0"
        aria-label={label}
      />
      <div className="flex flex-col min-w-0">
        <span className="text-xs font-medium text-[var(--color-text)] truncate">{label}</span>
        <span className="text-xs text-[var(--color-text-secondary)] font-mono">{value}</span>
      </div>
    </div>
  );
}
