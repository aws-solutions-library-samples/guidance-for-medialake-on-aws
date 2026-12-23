/**
 * Platform → Tenant Defaults.
 *
 * A platform-admin surface for the default tenant settings that new tenants
 * inherit. Reads and WRITES the platform-plane system settings
 * (`GET`/`PATCH /config/system`, gated `config:update`). The whole `/platform`
 * subtree is gated by the parent layout's platform-authority guard.
 *
 * `apiKeysEnabled` is the one tenant setting. `semanticSearch` and
 * `workflowCanvas` were removed: nothing read them, so their switches changed
 * nothing. Onboarding has its own record and its own surface.
 */

import { createFileRoute } from '@tanstack/react-router';
import { SlidersHorizontal } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Surface, Switch } from '@/shared/components/ui/primitives';
import { useSystemSettings, useUpdateSystemSettings } from '@/features/config';

export const Route = createFileRoute('/_layout/platform/tenant-config')({
  component: TenantConfigPage,
});

// The toggleable tenant settings (mirrors the system settings' tenant defaults).
// Listed explicitly, never derived from the response: a stored record can still
// return removed members, and those must not grow a switch.
const SETTING_KEYS = [
  'apiKeysEnabled',
  // Reference libraries: off by default; a tenant opts in.
  'voiceLibrary',
  'characterLibrary',
  'styleLibrary',
] as const;
type SettingKey = (typeof SETTING_KEYS)[number];

function TenantConfigPage() {
  const { t } = useI18n(['settings', 'common']);
  const { data: settings, isLoading, isError } = useSystemSettings();
  const updateSettings = useUpdateSystemSettings();

  const defaults = settings?.tenantDefaults;
  // A failed or empty read must not render as "every setting is off" with live
  // switches: an admin would be toggling against a state the server never
  // reported, and the first write would look like it flipped something back.
  const defaultsUnavailable = !defaults;

  const handleToggle = (key: SettingKey, next: boolean) => {
    updateSettings.mutate({ tenantDefaults: { [key]: next } });
  };

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-2" data-onboarding="platform-tenant-config">
        <SlidersHorizontal className="w-5 h-5 text-primary" aria-hidden="true" />
        <div>
          <h1 className="text-xl font-semibold text-text">{t('TENANT_CONFIG.TITLE')}</h1>
          <p className="text-sm text-text-secondary">{t('TENANT_CONFIG.SUBTITLE')}</p>
        </div>
      </div>

      {/* Default tenant settings — editable */}
      <Surface variant="card">
        <Surface.Header>
          <h2 className="text-sm font-medium text-text">{t('TENANT_CONFIG.SETTINGS_TITLE')}</h2>
        </Surface.Header>
        <Surface.Body>
          <p className="text-xs text-text-secondary mb-3">{t('TENANT_CONFIG.SETTINGS_HELP')}</p>
          {isLoading ? (
            <p className="text-sm text-text-secondary">{t('common:STATUS.LOADING')}</p>
          ) : isError || defaultsUnavailable ? (
            <p className="rounded-md bg-status-warning-bg px-3 py-2 text-sm text-status-warning-text">
              {t('TENANT_CONFIG.SETTINGS_UNAVAILABLE')}
            </p>
          ) : (
            <ul className="space-y-2">
              {SETTING_KEYS.map((key) => {
                const enabled = defaults?.[key] ?? false;
                return (
                  <li key={key} className="flex items-center justify-between py-1">
                    <span className="text-sm text-text">{t(`TENANTS.${settingI18nKey(key)}`)}</span>
                    <Switch
                      isSelected={enabled}
                      isDisabled={updateSettings.isPending}
                      onChange={(next) => handleToggle(key, next)}
                      aria-label={t(`TENANTS.${settingI18nKey(key)}`)}
                    />
                  </li>
                );
              })}
            </ul>
          )}
        </Surface.Body>
      </Surface>
    </div>
  );
}

/** Map a tenant setting key to its existing TENANTS.* i18n label key. */
function settingI18nKey(key: SettingKey): string {
  const map: Record<SettingKey, string> = {
    apiKeysEnabled: 'API_KEYS',
    voiceLibrary: 'VOICE_LIBRARY',
    characterLibrary: 'CHARACTER_LIBRARY',
    styleLibrary: 'STYLE_LIBRARY',
  };
  return map[key] ?? key;
}
