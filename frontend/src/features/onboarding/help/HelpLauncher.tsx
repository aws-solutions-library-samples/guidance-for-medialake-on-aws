/**
 * HelpLauncher — the "?" button in the shell top bar's right cluster, before the notification
 * bell. It opens the contextual help panel.
 *
 * The shell top bar is on every page (Console, every Space, the root pages), so the button is
 * too; `ShellTopBar` mounts it, once. It used to float in the bottom right corner, which every
 * Space had to keep clear. In the bar it takes 32px; the bar's centre slot gives way to it (the
 * slot clips what a page puts in it), so it also fits a 390px bar. `?` (outside a text field)
 * opens the panel from the keyboard; the user menu is the third way in, so the button is never
 * the only route to help.
 *
 * It stays on screen while a tour runs: the last step of the basics tour points at it
 * (`data-onboarding="help-launcher"`).
 */

import { useEffect } from 'react';
import { CircleHelp } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button, Tooltip } from '@/shared/components/ui/primitives';
import { isTextEntryFocused } from '../engine/dom';
import { useIsHelpOpen, useOnboardingActions } from '../store/onboardingStore';

export function HelpLauncher() {
  const { t } = useI18n('onboarding');
  const { toggleHelp, openHelp } = useOnboardingActions();
  const isOpen = useIsHelpOpen();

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

  return (
    <Tooltip content={t('HELP_PANEL.LAUNCHER_HINT')} placement="bottom">
      <Button
        variant="unstyled"
        onPress={toggleHelp}
        aria-label={t('HELP_PANEL.LAUNCHER')}
        aria-expanded={isOpen}
        aria-haspopup="dialog"
        aria-keyshortcuts="?"
        data-onboarding="help-launcher"
        className={clsx(
          'flex h-8 w-8 shrink-0 items-center justify-center rounded-md text-text-secondary',
          'transition-colors duration-150 hover:text-primary',
          'focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary',
          isOpen && 'text-primary'
        )}
      >
        <CircleHelp className="h-5 w-5" aria-hidden="true" />
      </Button>
    </Tooltip>
  );
}
