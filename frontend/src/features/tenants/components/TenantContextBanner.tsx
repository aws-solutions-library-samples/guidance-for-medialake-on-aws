/**
 * TenantContextBanner — Appears when a platform admin has switched
 * into a different tenant's context.
 *
 * Shows "Managing: {tenantName}" and a "Return to Platform View" button
 * that switches back to the admin's home tenant.
 *
 * Uses GPU-only animation properties (transform + opacity) for entrance/exit.
 */

import { memo, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { ArrowLeft, Shield } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { useTenantSwitch } from '@/features/config/hooks/useTenantSwitch';
import { useTenantContext } from '@/features/tenants/hooks/useTenantContext';
import { useTenant } from '@/features/tenants/api/tenantHooks';
import { logger } from '@/utils/logger';

export const TenantContextBanner = memo(function TenantContextBanner() {
  const { t } = useI18n('settings');
  const { isSwitched, currentTenantId, homeTenantId, isPlatformAdmin } = useTenantContext();
  const { switchTenant, isPending } = useTenantSwitch();
  // Only fetch the tenant when the banner would actually show it — i.e. a platform
  // admin who has switched context. A non-admin lacks `tenants:read`, so firing this
  // unconditionally 403'd on every page load (the tenant name is only needed here).
  const { data: currentTenant } = useTenant(currentTenantId ?? '', {
    enabled: isPlatformAdmin && isSwitched,
  });
  const [isExiting, setIsExiting] = useState(false);

  // Only show for platform admins who have switched tenants
  const visible = isPlatformAdmin && isSwitched && !!currentTenantId;

  const handleReturn = async () => {
    if (!homeTenantId || isPending) return;
    try {
      setIsExiting(true);
      await switchTenant(homeTenantId);
      logger.info('[TenantContextBanner] Returned to home tenant', { homeTenantId });
    } catch {
      setIsExiting(false);
      logger.error('[TenantContextBanner] Failed to return to home tenant', { homeTenantId });
    }
  };

  const tenantName = currentTenant?.name ?? currentTenantId ?? '';

  return (
    <AnimatePresence>
      {visible && !isExiting && (
        <motion.div
          initial={{ opacity: 0, transform: 'translateY(-100%)' }}
          animate={{ opacity: 1, transform: 'translateY(0%)' }}
          exit={{ opacity: 0, transform: 'translateY(-100%)' }}
          transition={{ duration: 0.3, ease: 'easeOut' }}
          className={clsx(
            'relative z-30 flex items-center justify-between gap-4 px-4 py-2',
            'bg-warning/10 border-b border-warning/20',
            'overlay-blur'
          )}
          role="status"
          aria-live="polite"
        >
          <div className="flex items-center gap-2 min-w-0">
            <Shield className="w-4 h-4 text-warning shrink-0" />
            <span className="text-sm font-medium text-warning truncate">
              {t('PLATFORM.CONTEXT_BANNER.MANAGING', { tenantName })}
            </span>
          </div>

          <Button
            variant="ghost"
            size="sm"
            onPress={handleReturn}
            isDisabled={isPending}
            className={clsx(
              'shrink-0 text-warning hover:bg-warning/10',
              'flex items-center gap-1.5 text-xs font-medium'
            )}
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            {isPending ? t('TENANTS.SWITCHING') : t('PLATFORM.CONTEXT_BANNER.RETURN')}
          </Button>
        </motion.div>
      )}
    </AnimatePresence>
  );
});
