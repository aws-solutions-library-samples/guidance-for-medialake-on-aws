/**
 * SetupPage — /help/setup: the setup checklists and sample data, inside the user
 * guide — the one place setup lives. Tours live in the Tours dialog (user menu →
 * Tours), not here.
 */

import { ClipboardList, Compass } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { useTourAudience } from '../registry/registry';
import { PlatformSetupChecklist, TenantSetupChecklist } from '../checklists/GettingStartedPanel';
import { SampleDataControl } from '../checklists/SampleDataControl';
import { useOnboardingActions } from '../store/onboardingStore';

export function SetupPage() {
  const { t } = useI18n('onboarding');
  const ctx = useTourAudience();
  const { openTours } = useOnboardingActions();
  const isAdmin = ctx.isPlatformAdmin || ctx.isTenantAdmin;

  return (
    <div className="mx-auto max-w-3xl space-y-8 px-6 py-8">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold text-text">
            <ClipboardList className="h-6 w-6 text-primary" aria-hidden="true" />
            {t('SETUP_PAGE.TITLE')}
          </h1>
          <p className="mt-1 text-text-secondary">
            {isAdmin ? t('SETUP_PAGE.DESC_ADMIN') : t('SETUP_PAGE.DESC')}
          </p>
        </div>
        <Button variant="secondary" size="sm" onPress={openTours}>
          <Compass className="mr-1 h-4 w-4" aria-hidden="true" />
          {t('SETUP_PAGE.OPEN_TOURS')}
        </Button>
      </header>

      {isAdmin && (
        <section aria-labelledby="setup-checklists" className="space-y-3">
          <h2 id="setup-checklists" className="text-lg font-semibold text-text">
            {t('HUB.SETUP')}
          </h2>
          {ctx.isPlatformAdmin && <PlatformSetupChecklist ctx={ctx} />}
          {ctx.isTenantAdmin && <TenantSetupChecklist ctx={ctx} />}
        </section>
      )}

      <section
        aria-labelledby="setup-sample"
        className={clsx(surfaceClasses('card'), 'space-y-2 p-4')}
      >
        <h2 id="setup-sample" className="text-base font-semibold text-text">
          {t('SAMPLE.TITLE')}
        </h2>
        <p className="text-sm text-text-secondary">{t('SAMPLE.DESC')}</p>
        <SampleDataControl />
      </section>
    </div>
  );
}
