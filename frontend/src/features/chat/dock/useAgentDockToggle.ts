/**
 * Show or hide the "Ask the assistant" box from anywhere: the box's own hide button, the
 * command palette (⌘K) and the user menu.
 *
 * The first time a user hides it, a notice says how to bring it back, with Undo. It is shown
 * once per user, ever: hiding a box and then not finding the way back is the failure this
 * guards against, and a reminder on every hide would be noise for someone who knows.
 * (The profile page switch does not use this: a user on that page is looking at the way back.)
 */
import { useCallback } from 'react';
import { useI18n } from '@/i18n';
import { toast } from '@/shared/toast';
import { modShortcutLabel } from '@/shared/utils/platform';
import { useAgentDockPreference } from '@/features/me/hooks/useAgentDockPreference';

/** How long the notice stays: long enough to read two sentences and reach Undo. */
const NOTICE_MS = 10_000;
/** One id, so Undo can close the notice it came from. */
const NOTICE_ID = 'agent-dock-hidden';

export function useAgentDockToggle(): {
  shown: boolean;
  show: () => void;
  hide: () => void;
  toggle: () => void;
} {
  const { t } = useI18n('chat');
  const { shown, noticeSeen, setEnabled } = useAgentDockPreference();

  const show = useCallback(() => setEnabled(true), [setEnabled]);

  const hide = useCallback(() => {
    setEnabled(false, { markNoticeSeen: !noticeSeen });
    if (noticeSeen) return;
    toast.info(t('DOCK.HIDDEN_TITLE'), {
      id: NOTICE_ID,
      description: t('DOCK.HIDDEN_BODY', {
        palette: modShortcutLabel('k'),
        shortcut: modShortcutLabel('i'),
      }),
      duration: NOTICE_MS,
      action: {
        label: t('DOCK.UNDO'),
        // The box is back; a notice about how to bring it back would be stale.
        onClick: () => {
          setEnabled(true);
          toast.dismiss(NOTICE_ID);
        },
      },
    });
  }, [noticeSeen, setEnabled, t]);

  const toggle = useCallback(() => (shown ? hide() : show()), [hide, show, shown]);

  return { shown, show, hide, toggle };
}
