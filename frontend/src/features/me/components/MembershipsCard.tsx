/**
 * MembershipsCard
 *
 * Shows the signed-in user's tenant memberships on the canonical `/me` surface —
 * each with a role Chip and an "active" marker. Read-only; switching the active
 * tenant is done from the TopBar switcher. Part of "view their
 * memberships in one place".
 */

import clsx from 'clsx';
import { Building2, Check } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Chip, Skeleton } from '@/config/design-system';
import { surfaceClasses } from '@/config/surface';
import { useMyTenants } from '@/features/config/api/configHooks';

export function MembershipsCard() {
  const { t } = useI18n('settings');
  const { data: tenants, isLoading } = useMyTenants();

  if (isLoading) {
    return (
      <div className={clsx(surfaceClasses('card'), 'p-6')}>
        <Skeleton className="w-40 h-6 rounded-lg mb-4" />
        <div className="space-y-2">
          <Skeleton className="w-full h-10 rounded-lg" />
          <Skeleton className="w-full h-10 rounded-lg" />
        </div>
      </div>
    );
  }

  const roleLabel = (role: string) => t(`TENANTS.ROLE_${role.toUpperCase()}` as string);

  return (
    <div className={clsx(surfaceClasses('card'), 'p-6')}>
      <div className="flex items-center gap-2 mb-4">
        <Building2 className="w-5 h-5 text-primary" aria-hidden="true" />
        <h3 className="text-base font-semibold text-text">{t('TENANTS.MY_MEMBERSHIPS')}</h3>
      </div>

      {!tenants || tenants.length === 0 ? (
        <p className="text-sm text-text-secondary">{t('TENANTS.NO_MEMBERSHIPS')}</p>
      ) : (
        <ul className="space-y-2">
          {tenants.map((tenant) => (
            <li
              key={tenant.tenantId}
              className="flex items-center gap-2 px-3 py-2 rounded-lg bg-surface/40"
            >
              <span className="flex-1 min-w-0 truncate text-sm text-text">{tenant.name}</span>
              <Chip>{roleLabel(tenant.role)}</Chip>
              {tenant.isActive && (
                <span className="flex items-center gap-1 text-xs text-primary">
                  <Check className="w-3 h-3" aria-hidden="true" />
                  {t('TENANTS.ACTIVE')}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
