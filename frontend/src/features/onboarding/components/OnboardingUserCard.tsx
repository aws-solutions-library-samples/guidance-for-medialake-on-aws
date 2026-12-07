/**
 * OnboardingUserCard — the user's own "don't show me onboarding prompts" switch,
 * on the profile page. Off means no welcome dialog and no first-visit tour offers
 * for this user, ever again, until they switch it back. Tours stay available from
 * the menu and the "?" button.
 */

import { Compass } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Switch } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { useOnboardingSettings, useOnboardingWriter } from '../persistence/onboardingProgress';
import { useOnboardingActions } from '../store/onboardingStore';
import { Button } from '@/shared/components/ui/primitives';

export function OnboardingUserCard() {
  const { t } = useI18n('onboarding');
  const { onboarding, isLoading } = useOnboardingSettings();
  const { setPromptsDisabled } = useOnboardingWriter();
  const { openTours } = useOnboardingActions();
  const promptsOn = !onboarding?.promptsDisabled;

  return (
    <section
      className={clsx(surfaceClasses('card'), 'p-6')}
      role="region"
      aria-label={t('USER_CARD.TITLE')}
    >
      <div className="mb-4 flex items-center gap-2">
        <Compass className="h-5 w-5 text-primary" aria-hidden="true" />
        <h2 className="text-lg font-semibold text-text">{t('USER_CARD.TITLE')}</h2>
      </div>
      <div className="flex items-start justify-between gap-4">
        <div>
          <p className="text-sm font-medium text-text">{t('USER_CARD.PROMPTS_LABEL')}</p>
          <p className="text-sm text-text-secondary">{t('USER_CARD.PROMPTS_DESC')}</p>
        </div>
        <Switch
          isSelected={promptsOn}
          isDisabled={isLoading}
          onChange={(next) => setPromptsDisabled(!next)}
          aria-label={t('USER_CARD.PROMPTS_LABEL')}
        />
      </div>
      <div className="mt-4 border-t border-border pt-4">
        <Button variant="ghost" size="sm" onPress={openTours}>
          {t('USER_CARD.OPEN_TOURS')}
        </Button>
      </div>
    </section>
  );
}
