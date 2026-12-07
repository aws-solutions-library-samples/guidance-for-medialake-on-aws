/**
 * OnboardingAdminCard — tenant administrators' control over onboarding prompts.
 *
 * One switch: whether users of THIS tenant are greeted on first login and offered
 * a tour when they first open an area. Off means nobody in the tenant sees those
 * prompts uninvited; tours, the Setup page and the guide stay reachable from the
 * menu and the "?" button. Platform administrators also see the deployment-wide
 * controls (the platform kill switch and the platform-setup reset).
 *
 * Self-gated on the permission the backend checks for the write (config:update), so
 * nobody sees a switch they cannot flip. Drop it into any admin settings page
 * (Settings → General).
 */

import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { Switch, Button, toast } from '@/shared/components/ui/primitives';
import {
  useResetSystemOnboarding,
  useSystemOnboarding,
  useTenantOnboardingPolicy,
  useUpdateSystemOnboarding,
  useUpdateTenantOnboardingPolicy,
} from '../api/onboardingHooks';

export function OnboardingAdminCard() {
  const { t } = useI18n('onboarding');
  const { can } = usePermission();
  const policy = useTenantOnboardingPolicy();
  const updatePolicy = useUpdateTenantOnboardingPolicy();
  const system = useSystemOnboarding();
  const updateSystem = useUpdateSystemOnboarding();
  const resetSystem = useResetSystemOnboarding();

  // The same gate the backend applies to the platform record: a platform-plane
  // scope (the platform-operators set), never a group or team name.
  const isPlatformAdmin = can('manage', 'Platform');

  if (!can('update', 'Config')) return null;

  const tenantEnabled = policy.data?.enabled ?? true;
  const platformEnabled = system.data?.enabled ?? true;

  return (
    <section className="rounded-xl border border-border bg-surface p-6 space-y-5">
      <div>
        <h2 className="text-lg font-semibold text-text">{t('ADMIN.TITLE')}</h2>
        <p className="text-sm text-text-secondary mt-1">{t('ADMIN.DESCRIPTION')}</p>
      </div>

      <div className="flex items-start justify-between gap-4">
        <div>
          <p className="text-sm font-medium text-text">{t('ADMIN.TENANT_ENABLE_LABEL')}</p>
          <p className="text-sm text-text-secondary">{t('ADMIN.TENANT_ENABLE_DESC')}</p>
          {!platformEnabled && (
            <p className="mt-1 text-xs text-warning">{t('ADMIN.PLATFORM_OFF_NOTE')}</p>
          )}
        </div>
        <Switch
          isSelected={tenantEnabled}
          isDisabled={policy.isLoading || updatePolicy.isPending}
          onChange={(next) =>
            updatePolicy.mutate(
              { enabled: next },
              { onError: () => toast.error(t('ADMIN.SAVE_FAILED')) }
            )
          }
          aria-label={t('ADMIN.TENANT_ENABLE_LABEL')}
        />
      </div>

      {isPlatformAdmin && (
        <>
          <div className="flex items-start justify-between gap-4 border-t border-border pt-5">
            <div>
              <p className="text-sm font-medium text-text">{t('ADMIN.ENABLE_LABEL')}</p>
              <p className="text-sm text-text-secondary">{t('ADMIN.ENABLE_DESC')}</p>
            </div>
            <Switch
              isSelected={platformEnabled}
              isDisabled={system.isLoading || updateSystem.isPending}
              onChange={(next) => updateSystem.mutate({ enabled: next })}
              aria-label={t('ADMIN.ENABLE_LABEL')}
            />
          </div>

          <div className="flex items-start justify-between gap-4 border-t border-border pt-5">
            <div>
              <p className="text-sm font-medium text-text">{t('ADMIN.RESET_LABEL')}</p>
              <p className="text-sm text-text-secondary">{t('ADMIN.RESET_DESC')}</p>
            </div>
            <Button
              variant="outline"
              size="sm"
              onPress={() =>
                resetSystem.mutate(undefined, {
                  onSuccess: () => toast.success(t('ADMIN.RESET_DONE')),
                })
              }
              isDisabled={resetSystem.isPending}
            >
              {t('ADMIN.RESET_ACTION')}
            </Button>
          </div>
        </>
      )}
    </section>
  );
}
