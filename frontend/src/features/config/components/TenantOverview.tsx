/**
 * Tenant Overview Component
 *
 * Displays the current tenant configuration including limits,
 * feature flags, and branding. Read-only for tenant admins.
 */

import { motion } from 'framer-motion';

import { Building2, Gauge, ToggleRight } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Chip } from '@/config/design-system';
import { Surface, Skeleton } from '@/shared/components/ui/primitives';
import { formatNumber } from '@/shared/utils';
import type { Tenant } from '../types/config.types';

interface TenantOverviewProps {
  tenant: Tenant | undefined;
  isLoading: boolean;
}

interface LimitItemProps {
  label: string;
  value: number;
  max?: number;
}

function LimitItem({ label, value }: LimitItemProps) {
  return (
    <div className="flex items-center justify-between py-2 px-3 rounded-lg bg-surface/30">
      <span className="text-sm text-text-secondary">{label}</span>
      <span className="text-sm font-semibold text-text tabular-nums">{formatNumber(value)}</span>
    </div>
  );
}

export function TenantOverview({ tenant, isLoading }: TenantOverviewProps) {
  const { t } = useI18n('settings');

  if (isLoading) {
    return (
      <Surface variant="card" className="p-6" role="region" aria-label={t('GENERAL.TITLE')}>
        <Skeleton className="w-40 h-6 rounded-lg mb-4" />
        <div className="space-y-2">
          <Skeleton className="w-full h-10 rounded-lg" />
          <Skeleton className="w-full h-10 rounded-lg" />
          <Skeleton className="w-full h-10 rounded-lg" />
        </div>
      </Surface>
    );
  }

  if (!tenant) return null;

  const settings = tenant.settings;
  const enabledSettings = Object.entries(settings).filter(([, v]) => v);
  const disabledSettings = Object.entries(settings).filter(([, v]) => !v);

  return (
    <div className="space-y-6">
      {/* Tenant Info */}
      <motion.div
        initial={{ opacity: 0, y: 20 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3 }}
      >
        <Surface variant="card" className="p-6" role="region" aria-label={t('GENERAL.TITLE')}>
          <div className="flex items-center gap-2 mb-4">
            <Building2 className="w-5 h-5 text-primary" />
            <h2 className="text-lg font-semibold text-text">{tenant.name}</h2>
            {tenant.isDefault && (
              <Chip size="sm" color="accent">
                {t('GENERAL.DEFAULT_TENANT')}
              </Chip>
            )}
          </div>
          <p className="text-sm text-text-secondary mb-1">
            {t('GENERAL.TENANT_ID')}: <span className="font-mono text-text">{tenant.tenantId}</span>
          </p>
        </Surface>
      </motion.div>

      {/* Limits */}
      <motion.div
        initial={{ opacity: 0, y: 20 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.1 }}
      >
        <Surface variant="card" className="p-6" role="region" aria-label={t('GENERAL.LIMITS')}>
          <div className="flex items-center gap-2 mb-4">
            <Gauge className="w-5 h-5 text-primary" />
            <h2 className="text-lg font-semibold text-text">{t('GENERAL.LIMITS')}</h2>
          </div>
          <div className="space-y-2">
            <LimitItem label={t('GENERAL.MAX_USERS')} value={tenant.limits.maxUsers} />
            <LimitItem label={t('GENERAL.MAX_STORAGE_GB')} value={tenant.limits.maxStorageGb} />
            <LimitItem label={t('GENERAL.MAX_ASSETS')} value={tenant.limits.maxAssets} />
            <LimitItem label={t('GENERAL.MAX_COLLECTIONS')} value={tenant.limits.maxCollections} />
          </div>
        </Surface>
      </motion.div>

      {/* Settings */}
      <motion.div
        initial={{ opacity: 0, y: 20 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3, delay: 0.2 }}
      >
        <Surface variant="card" className="p-6" role="region" aria-label={t('GENERAL.SETTINGS')}>
          <div className="flex items-center gap-2 mb-4">
            <ToggleRight className="w-5 h-5 text-primary" />
            <h2 className="text-lg font-semibold text-text">{t('GENERAL.SETTINGS')}</h2>
          </div>
          <div className="flex flex-wrap gap-2">
            {enabledSettings.map(([key]) => (
              <Chip key={key} size="sm" color="success">
                {key}
              </Chip>
            ))}
            {disabledSettings.map(([key]) => (
              <Chip key={key} size="sm" color="default">
                {key}
              </Chip>
            ))}
          </div>
        </Surface>
      </motion.div>
    </div>
  );
}
