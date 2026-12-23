/**
 * HelpLauncher — the floating "?" in the bottom-right corner that opens the
 * contextual help panel.
 *
 * Bottom-right rather than the top bar: the top bar's right cluster was already
 * five buttons wide, and one more pushed the search box over. The corner is free
 * for ordinary users, and the right-hand slide panels (chat, asset bin,
 * notifications; z 45) deliberately cover it when open — their content wins, and
 * the help panel itself is a dialog at z 50 so it still opens above them. `?`
 * (outside a text field) opens it from the keyboard; the user menu is the third
 * way in, so the button is never the only route to help.
 */

import { useEffect } from 'react';
import { CircleHelp } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button, Tooltip } from '@/shared/components/ui/primitives';
import { isTextEntryFocused } from '@/features/onboarding/engine/dom';
import { useIsTourRunning } from '@/features/onboarding/engine/tourStore';
import { useIsHelpOpen, useOnboardingActions } from '@/features/onboarding/store/onboardingStore';

/** Below the slide panels (45) so an open panel covers the button. */
export const HELP_LAUNCHER_Z = 44;

export function FloatingHelpLauncher() {
  const { t } = useI18n('onboarding');
  const { toggleHelp, openHelp } = useOnboardingActions();
  const isOpen = useIsHelpOpen();
  const running = useIsTourRunning();

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== '?' || e.metaKey || e.ctrlKey || e.altKey || e.defaultPrevented) return;
      if (isTextEntryFocused()) return;
      e.preventDefault();
      openHelp();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [openHelp]);

  // Hidden while a tour runs: a tour may be pointing near the corner, and the
  // help panel is where tours are started from, not something to open mid-tour.
  if (running) return null;

  return (
    <Tooltip content={t('HELP_PANEL.LAUNCHER_HINT')} placement="left">
      <Button
        variant="unstyled"
        onPress={toggleHelp}
        aria-label={t('HELP_PANEL.LAUNCHER')}
        aria-expanded={isOpen}
        aria-haspopup="dialog"
        aria-keyshortcuts="?"
        data-onboarding="help-launcher"
        style={{ zIndex: HELP_LAUNCHER_Z }}
        className={clsx(
          'fixed bottom-6 right-6 flex h-11 w-11 items-center justify-center rounded-full',
          'surface-elevated-backdrop border border-border text-text-secondary shadow-lg',
          'transition-[transform,color,box-shadow] duration-200 hover:scale-105 hover:text-primary',
          'focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary',
          isOpen && 'text-primary'
        )}
      >
        <CircleHelp className="h-5 w-5" aria-hidden="true" />
      </Button>
    </Tooltip>
  );
}
