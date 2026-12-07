/**
 * Platform → Tenant Defaults.
 *
 * A platform-admin surface for the default tenant feature catalog that new
 * tenants inherit. Reads and WRITES the platform-plane system settings
 * (`GET`/`PATCH /config/system`, gated `config:update`). The whole `/platform`
 * subtree is gated by the parent layout's platform-authority guard.
 *
 * Only the three real system-settings flags are editable here. `onboardingEnabled`
 * is NOT a system-settings flag (it lives in the system-onboarding record), so it
 * is intentionally absent from this surface.
 */

import { createFileRoute } from '@tanstack/react-router';
import { SlidersHorizontal } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Surface, Switch } from '@/shared/components/ui/primitives';
import { useSystemSettings, useUpdateSystemSettings } from '@/features/config';

export const Route = createFileRoute('/_layout/platform/tenant-config')({
  component: TenantConfigPage,
});

// The real, toggleable tenant feature catalog (mirrors the system-settings
// feature flags — aiTagging/videoTranscription were removed as they are
// workflows, not features). onboardingEnabled is intentionally excluded: it is
// not a system-settings flag (it lives in the system-onboarding record), so a
// toggle here would be a no-op that always reads off.
const FEATURE_KEYS = ['semanticSearch', 'workflowCanvas', 'apiKeys'] as const;
type FeatureKey = (typeof FEATURE_KEYS)[number];

function TenantConfigPage() {
  const { t } = useI18n(['settings', 'common']);
  const { data: settings, isLoading, isError } = useSystemSettings();
  const updateSettings = useUpdateSystemSettings();

  const features = settings?.featureFlags;
  // A failed or empty read must not render as "every feature is off" with live
  // switches: an admin would be toggling against a state the server never
  // reported, and the first write would look like it flipped something back.
  const flagsUnavailable = !features;

  const handleToggle = (key: FeatureKey, next: boolean) => {
    updateSettings.mutate({ featureFlags: { [key]: next } });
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

      {/* Default feature catalog — editable */}
      <Surface variant="card">
        <Surface.Header>
          <h2 className="text-sm font-medium text-text">{t('TENANT_CONFIG.FEATURES_TITLE')}</h2>
        </Surface.Header>
        <Surface.Body>
          <p className="text-xs text-text-secondary mb-3">{t('TENANT_CONFIG.FEATURES_HELP')}</p>
          {isLoading ? (
            <p className="text-sm text-text-secondary">{t('common:STATUS.LOADING')}</p>
          ) : isError || flagsUnavailable ? (
            <p className="rounded-md bg-status-warning-bg px-3 py-2 text-sm text-status-warning-text">
              {t('TENANT_CONFIG.FLAGS_UNAVAILABLE')}
            </p>
          ) : (
            <ul className="space-y-2">
              {FEATURE_KEYS.map((key) => {
                const enabled = features?.[key] ?? false;
                return (
                  <li key={key} className="flex items-center justify-between py-1">
                    <span className="text-sm text-text">{t(`TENANTS.${featureI18nKey(key)}`)}</span>
                    <Switch
                      isSelected={enabled}
                      isDisabled={updateSettings.isPending}
                      onChange={(next) => handleToggle(key, next)}
                      aria-label={t(`TENANTS.${featureI18nKey(key)}`)}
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

/** Map a feature flag key to its existing TENANTS.* i18n label key. */
function featureI18nKey(key: FeatureKey): string {
  const map: Record<FeatureKey, string> = {
    semanticSearch: 'SEMANTIC_SEARCH',
    workflowCanvas: 'WORKFLOW_CANVAS',
    apiKeys: 'API_KEYS',
  };
  return map[key] ?? key;
}
