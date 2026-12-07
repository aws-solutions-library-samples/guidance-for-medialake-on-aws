/**
 * OrgThemeSettings — Admin page for managing org-wide theme defaults,
 * restrictions, and branding.
 *
 * Reads from Zustand store hooks and manages local state. Embeds
 * TenantBrandingEditor as a sub-section.
 *
 * Organization (admin-created) themes are read from the store, which the app
 * shell fills from the self-scoped `config/theme-runtime`. There is no
 * `config/themes` CRUD on any backend yet, so this page neither lists them from
 * that endpoint nor offers publish / delete / edit: every such call was a 403.
 */

import { useState, useCallback, useMemo } from 'react';
import { useI18n } from '@/i18n';
import {
  Button,
  Surface,
  Select,
  SelectItem,
  Switch,
  Checkbox,
  Input,
  Separator,
} from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import {
  useAdminThemes,
  useOrgThemePolicy,
  useThemeActions,
  builtInThemes,
} from '@/stores/themeStore';
import {
  BUILT_IN_THEME_IDS,
  type BuiltInThemeId,
  type ColorMode,
  type ThemeId,
  type TenantBranding,
  type OrgThemePolicy,
} from '@/config/theme-types';
import { useUpdateOrgThemePolicy, useOrgThemePolicyQuery } from '../api';
import { TenantBrandingEditor } from './TenantBrandingEditor';

// Helpers

const DEFAULT_BRANDING: TenantBranding = {
  faviconUrl: null,
  smallLogoUrl: null,
  fullLogoUrl: null,
  logoAltText: '',
  orgDisplayName: '',
};

// Component

export interface OrgThemeSettingsProps {
  /**
   * Which portion to render. `themes` = org defaults + primary lock + built-in
   * visibility + org themes + Save; `branding` = the tenant branding editor;
   * `all` = everything (legacy single-page layout). Drives the tabbed
   * Appearance page (Themes | Branding).
   */
  section?: 'themes' | 'branding' | 'all';
}

interface OrgThemeSettingsFormProps extends OrgThemeSettingsProps {
  orgPolicy: OrgThemePolicy | null;
  adminThemes: ReturnType<typeof useAdminThemes>;
}

function policyFormKey(policy: OrgThemePolicy | null): string {
  if (!policy) return 'defaults';
  const { branding } = policy;
  return JSON.stringify([
    policy.tenantId,
    policy.defaultThemeId,
    policy.defaultColorMode,
    policy.defaultReduceEffects,
    policy.lockedPrimaryColor,
    policy.hiddenBuiltInThemes,
    branding.faviconUrl,
    branding.smallLogoUrl,
    branding.fullLogoUrl,
    branding.logoAltText,
    branding.orgDisplayName,
  ]);
}

/**
 * Load the authoritative policy outside the stateful form. On a direct route
 * load both the shell bootstrap and this admin query are asynchronous; keying
 * the child by the resolved snapshot gives React a new form instance when the
 * real policy replaces defaults, rather than leaving one-time useState values
 * stale and allowing Save to overwrite the server policy.
 */
export function OrgThemeSettings({ section = 'all' }: OrgThemeSettingsProps = {}) {
  const storeOrgPolicy = useOrgThemePolicy();
  const { data: apiOrgPolicy } = useOrgThemePolicyQuery();
  const orgPolicy = apiOrgPolicy ?? storeOrgPolicy;
  // Filled by the app shell's theme-runtime load (see the module comment).
  const adminThemes = useAdminThemes();
  return (
    <OrgThemeSettingsForm
      key={policyFormKey(orgPolicy)}
      section={section}
      orgPolicy={orgPolicy}
      adminThemes={adminThemes}
    />
  );
}

function OrgThemeSettingsForm({
  section = 'all',
  orgPolicy,
  adminThemes,
}: OrgThemeSettingsFormProps) {
  const { t } = useI18n('settings');
  const showThemes = section !== 'branding';
  const showBranding = section !== 'themes';
  const actions = useThemeActions();

  // Mutations only — the policy query belongs to the wrapper above.
  const updatePolicyMutation = useUpdateOrgThemePolicy();

  // Local state mirrors the keyed policy snapshot for editing
  const [defaultThemeId, setDefaultThemeId] = useState<ThemeId>(
    orgPolicy?.defaultThemeId ?? 'aurora'
  );
  const [defaultColorMode, setDefaultColorMode] = useState<ColorMode>(
    orgPolicy?.defaultColorMode ?? 'dark'
  );
  const [defaultReduceEffects, setDefaultReduceEffects] = useState<boolean>(
    orgPolicy?.defaultReduceEffects ?? false
  );
  const [lockPrimary, setLockPrimary] = useState(orgPolicy?.lockedPrimaryColor != null);
  const [lockedColor, setLockedColor] = useState(orgPolicy?.lockedPrimaryColor ?? '#6366f1');
  const [hiddenThemes, setHiddenThemes] = useState<Set<BuiltInThemeId>>(
    new Set(orgPolicy?.hiddenBuiltInThemes ?? [])
  );
  const [isSaving, setIsSaving] = useState(false);

  // Build theme options: built-in + published admin themes
  const themeOptions = useMemo(() => {
    const options: { id: string; label: string }[] = BUILT_IN_THEME_IDS.map((id) => ({
      id,
      label: builtInThemes[id].displayName,
    }));
    for (const at of adminThemes) {
      if (at.isPublished) {
        options.push({ id: at.id, label: at.name });
      }
    }
    return options;
  }, [adminThemes]);

  // Toggle a built-in theme's visibility
  const handleThemeVisibilityToggle = useCallback((themeId: BuiltInThemeId, isVisible: boolean) => {
    setHiddenThemes((prev) => {
      const next = new Set(prev);
      if (isVisible) {
        next.delete(themeId);
      } else {
        next.add(themeId);
      }
      return next;
    });
  }, []);

  // Branding save callback — persists via org theme policy API
  const handleBrandingSave = useCallback(
    (branding: Partial<TenantBranding>) => {
      updatePolicyMutation.mutate(
        { branding: { ...(orgPolicy?.branding ?? DEFAULT_BRANDING), ...branding } },
        {
          onSuccess: (updatedPolicy) => {
            actions.setOrgThemePolicy(updatedPolicy);
            logger.info('[OrgThemeSettings] Branding saved via API', { branding });
          },
        }
      );
    },
    [orgPolicy, updatePolicyMutation, actions]
  );

  // Save all settings via Config Service API
  const handleSave = useCallback(async () => {
    setIsSaving(true);
    try {
      const policyUpdate = {
        defaultThemeId,
        defaultColorMode,
        defaultReduceEffects,
        lockedPrimaryColor: lockPrimary ? lockedColor : null,
        hiddenBuiltInThemes: Array.from(hiddenThemes) as string[],
      };
      updatePolicyMutation.mutate(policyUpdate, {
        onSuccess: (updatedPolicy) => {
          actions.setOrgThemePolicy(updatedPolicy);
          logger.info('[OrgThemeSettings] Settings saved via API', { policy: updatedPolicy });
        },
        onSettled: () => {
          setIsSaving(false);
        },
      });
    } catch (err) {
      logger.error('[OrgThemeSettings] Save failed', { error: err });
      setIsSaving(false);
    }
  }, [
    defaultThemeId,
    defaultColorMode,
    defaultReduceEffects,
    lockPrimary,
    lockedColor,
    hiddenThemes,
    actions,
    updatePolicyMutation,
  ]);

  return (
    <div className="flex flex-col gap-6 max-w-4xl">
      {/* Page header — only in the legacy single-page layout; the tabbed
          Appearance page supplies its own heading + tab labels. */}
      {section === 'all' && (
        <div>
          <h2 className="text-xl font-semibold text-[var(--color-text)]">
            {t('ORG_THEME_SETTINGS.TITLE')}
          </h2>
          <p className="text-sm text-[var(--color-text-secondary)] mt-1">
            {t('ORG_THEME_SETTINGS.DESC')}
          </p>
        </div>
      )}

      {showThemes && (
        <>
          {/* Section 1: Organization Defaults */}
          <Surface variant="card">
            <Surface.Header>
              <h3 className="text-base font-semibold text-[var(--color-text)]">
                {t('ORG_THEME_SETTINGS.SECTION_DEFAULTS')}
              </h3>
            </Surface.Header>
            <Surface.Body className="flex flex-col gap-5">
              {/* Default theme */}
              <div className="flex flex-col gap-1">
                <Select
                  label={t('ORG_THEME_SETTINGS.DEFAULT_THEME_LABEL')}
                  items={themeOptions}
                  selectedKey={defaultThemeId}
                  onSelectionChange={(key) => setDefaultThemeId(key as string)}
                >
                  {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
                </Select>
                <p className="text-xs text-[var(--color-text-secondary)]">
                  {t('ORG_THEME_SETTINGS.DEFAULT_THEME_DESC')}
                </p>
              </div>

              {/* Default color mode */}
              <Select
                label={t('ORG_THEME_SETTINGS.DEFAULT_COLOR_MODE_LABEL')}
                items={[
                  { id: 'light', label: t('ORG_THEME_SETTINGS.LIGHT') },
                  { id: 'dark', label: t('ORG_THEME_SETTINGS.DARK') },
                ]}
                selectedKey={defaultColorMode}
                onSelectionChange={(key) => setDefaultColorMode(key as ColorMode)}
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>

              {/* Default reduce-effects setting for new users */}
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-sm font-medium text-[var(--color-text)]">
                    {t('ORG_THEME_SETTINGS.DEFAULT_REDUCE_EFFECTS_LABEL')}
                  </p>
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {t('ORG_THEME_SETTINGS.DEFAULT_REDUCE_EFFECTS_DESC')}
                  </p>
                </div>
                <Switch
                  isSelected={defaultReduceEffects}
                  onChange={setDefaultReduceEffects}
                  aria-label={t('ORG_THEME_SETTINGS.DEFAULT_REDUCE_EFFECTS_LABEL')}
                />
              </div>
            </Surface.Body>
          </Surface>

          {/* Section 2: Primary Color Lock */}
          <Surface variant="card">
            <Surface.Header>
              <h3 className="text-base font-semibold text-[var(--color-text)]">
                {t('ORG_THEME_SETTINGS.SECTION_PRIMARY_LOCK')}
              </h3>
            </Surface.Header>
            <Surface.Body className="flex flex-col gap-4">
              <div className="flex items-center justify-between">
                <div>
                  <p className="text-sm font-medium text-[var(--color-text)]">
                    {t('ORG_THEME_SETTINGS.LOCK_PRIMARY_LABEL')}
                  </p>
                  <p className="text-xs text-[var(--color-text-secondary)]">
                    {t('ORG_THEME_SETTINGS.LOCK_PRIMARY_DESC')}
                  </p>
                </div>
                <Switch
                  isSelected={lockPrimary}
                  onChange={setLockPrimary}
                  aria-label={t('ORG_THEME_SETTINGS.LOCK_PRIMARY_LABEL')}
                />
              </div>

              {lockPrimary && (
                <div className="flex items-center gap-3">
                  <label className="text-sm text-[var(--color-text)]">
                    {t('ORG_THEME_SETTINGS.LOCKED_COLOR_LABEL')}
                  </label>
                  <input
                    type="color"
                    value={lockedColor}
                    onChange={(e) => setLockedColor(e.target.value)}
                    className="w-10 h-10 rounded-lg border border-[var(--surface-border)] cursor-pointer bg-transparent"
                    aria-label={t('ORG_THEME_SETTINGS.LOCKED_COLOR_LABEL')}
                  />
                  <Input
                    value={lockedColor}
                    onChange={setLockedColor}
                    size="sm"
                    aria-label={t('ORG_THEME_SETTINGS.LOCKED_COLOR_LABEL')}
                  />
                </div>
              )}
            </Surface.Body>
          </Surface>

          {/* Section 3: Built-in Theme Visibility */}
          <Surface variant="card">
            <Surface.Header>
              <h3 className="text-base font-semibold text-[var(--color-text)]">
                {t('ORG_THEME_SETTINGS.SECTION_THEME_VISIBILITY')}
              </h3>
              <p className="text-sm text-[var(--color-text-secondary)] mt-0.5">
                {t('ORG_THEME_SETTINGS.THEME_VISIBILITY_DESC')}
              </p>
            </Surface.Header>
            <Surface.Body>
              <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
                {BUILT_IN_THEME_IDS.map((themeId) => (
                  <Checkbox
                    key={themeId}
                    isSelected={!hiddenThemes.has(themeId)}
                    onChange={(isSelected) => handleThemeVisibilityToggle(themeId, isSelected)}
                  >
                    {builtInThemes[themeId].displayName}
                  </Checkbox>
                ))}
              </div>
            </Surface.Body>
          </Surface>

          {/* Save button — persists the theme policy (defaults / lock /
              visibility). Branding saves independently via its own editor. */}
          <div className="flex justify-end">
            <Button variant="primary" onPress={handleSave} isDisabled={isSaving}>
              {isSaving ? t('ORG_THEME_SETTINGS.SAVING') : t('ORG_THEME_SETTINGS.SAVE')}
            </Button>
          </div>
        </>
      )}

      {showBranding && (
        <>
          {section === 'all' && <Separator />}
          {/* Section 5: Tenant Branding */}
          <div>
            <h3 className="text-base font-semibold text-[var(--color-text)] mb-3">
              {t('ORG_THEME_SETTINGS.SECTION_BRANDING')}
            </h3>
            <TenantBrandingEditor
              branding={orgPolicy?.branding ?? DEFAULT_BRANDING}
              onSave={handleBrandingSave}
            />
          </div>
        </>
      )}
    </div>
  );
}
