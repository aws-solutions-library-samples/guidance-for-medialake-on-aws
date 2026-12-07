/**
 * UpdateBanner Component
 *
 * Passive banner shown when active.governingUpdate is present.
 * Offers Adopt (reset) and Dismiss actions. Never blocks interaction.
 */

import { useState } from 'react';
import { Button, Dialog } from '@/shared/components/ui/primitives';
import { ArrowUpCircle, X } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useResetDashboard, useDismissUpdate } from '../api';
import type { ActiveDashboard } from '../api/types';

interface UpdateBannerProps {
  activeDashboard: ActiveDashboard;
}

export function UpdateBanner({ activeDashboard }: UpdateBannerProps) {
  const { t } = useI18n('dashboard');
  const [isAdoptOpen, setIsAdoptOpen] = useState(false);
  const resetDashboard = useResetDashboard();
  const dismissUpdate = useDismissUpdate();

  const { governingUpdate } = activeDashboard;
  if (!governingUpdate) return null;

  const tierLabel =
    governingUpdate.tier === 'tenant-standard'
      ? t('MANAGEMENT.TIER_TENANT_STANDARD')
      : t('MANAGEMENT.TIER_PLATFORM_DEFAULT');

  const handleAdopt = () => {
    resetDashboard.mutate({} as Record<string, never>, {
      onSuccess: () => setIsAdoptOpen(false),
    });
  };

  const handleDismiss = () => {
    dismissUpdate.mutate({ id: activeDashboard.dashboardId });
  };

  return (
    <>
      <div className="flex items-center gap-3 px-4 py-2 rounded-lg bg-primary/10 border border-primary/20 mb-4">
        <ArrowUpCircle className="w-4 h-4 text-primary flex-shrink-0" />
        <span className="flex-1 text-sm text-text">
          {t('MANAGEMENT.UPDATE_AVAILABLE', { tier: tierLabel })}
        </span>
        <Button
          variant="ghost"
          size="sm"
          onPress={() => setIsAdoptOpen(true)}
          className="px-2 h-7 text-xs font-medium text-primary"
        >
          {t('MANAGEMENT.ADOPT')}
        </Button>
        <button
          onClick={handleDismiss}
          className="p-1 rounded hover:bg-surface transition-colors"
          aria-label={t('MANAGEMENT.DISMISS')}
        >
          <X className="w-3.5 h-3.5 text-text-secondary" />
        </button>
      </div>

      {/* Adopt Confirmation Dialog. The Dialog primitive owns the padding. */}
      <Dialog
        isOpen={isAdoptOpen}
        onClose={() => setIsAdoptOpen(false)}
        size="sm"
        aria-label={t('MANAGEMENT.ADOPT_TITLE')}
      >
        <div className="flex flex-col gap-3">
          <h3 className="text-lg font-semibold">{t('MANAGEMENT.ADOPT_TITLE')}</h3>
          <p className="text-sm text-text-secondary">
            {t('MANAGEMENT.ADOPT_CONFIRM', { tier: tierLabel })}
          </p>
          <div className="flex gap-3">
            <Button variant="ghost" onPress={() => setIsAdoptOpen(false)} className="flex-1">
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="primary"
              onPress={handleAdopt}
              isDisabled={resetDashboard.isPending}
              className="flex-1"
            >
              {t('MANAGEMENT.ADOPT')}
            </Button>
          </div>
        </div>
      </Dialog>
    </>
  );
}
