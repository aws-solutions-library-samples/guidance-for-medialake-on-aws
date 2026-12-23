import { createFileRoute } from '@tanstack/react-router';
import { motion } from 'framer-motion';
import { useI18n } from '@/i18n';
import { TenantOverview } from '@/features/config/components/TenantOverview';
import { TenantPolicyCard } from '@/features/config/components/TenantPolicyCard';
import { usePermission, Subjects } from '@/authorization';
import { OnboardingAdminCard } from '@/features/onboarding';
import { useTenant } from '@/features/tenants/api/tenantHooks';
import { useTenantContext } from '@/features/tenants/hooks/useTenantContext';

export const Route = createFileRoute('/_layout/settings/general')({
  component: GeneralSettingsPage,
});

function GeneralSettingsPage() {
  const { t } = useI18n('settings');
  // Show the ACTIVE tenant's config, not a hardcoded 'default' — a tenant admin
  // (or a platform admin who has switched) must see the tenant they're in.
  const { currentTenantId } = useTenantContext();
  const { data: tenant, isLoading } = useTenant(currentTenantId ?? 'default');
  const { can } = usePermission();

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6"
    >
      <div data-onboarding="settings-general">
        <h1 className="text-2xl font-bold text-text">{t('GENERAL.TENANT_CONFIG')}</h1>
        <p className="text-text-secondary mt-1">{t('GENERAL.TITLE')}</p>
      </div>

      <TenantOverview tenant={tenant} isLoading={isLoading} />

      <TenantPolicyCard canEdit={can('update', Subjects.SETTING)} />

      <OnboardingAdminCard />
    </motion.div>
  );
}
