/**
 * The prompt dock's state, shared by the dock, the page spacer and the shortcut.
 *
 * All three must live inside `ChatRuntimeMount`: whether the environment has an assistant at
 * all comes from its context.
 */
import { useMemo } from 'react';
import { useLocation } from '@tanstack/react-router';
import { useQueryClient } from '@tanstack/react-query';
import { useGlobalShortcut } from '@/hooks/useGlobalShortcuts';
import { useAgentDockPreference } from '@/features/me/hooks/useAgentDockPreference';
import { useChatActions, useChatIsOpen } from '../store';
import { useChatRuntimeStatus } from '../runtime/ChatAgentContext';
import { derivePageContext } from '../hooks/useContextPayload';
import {
  cachedDisplayName,
  isDockVisible,
  pageContextLabel,
  type PageContextLabel,
} from './dockRules';

/** The dock's textarea, for the shortcut. */
export const AGENT_DOCK_INPUT_ID = 'agent-prompt-dock-input';

/** Whether the dock shows on this page now. */
export function useAgentDockVisible(): boolean {
  const { pathname } = useLocation();
  const { enabled } = useAgentDockPreference();
  const chatOpen = useChatIsOpen();
  const { configured } = useChatRuntimeStatus();
  return isDockVisible({
    pathname,
    preference: enabled,
    chatOpen,
    assistantConfigured: configured,
  });
}

/**
 * What the next question would be asked about, named for the chip.
 *
 * Derived by the same function that builds the run's `activePageContext`, so the chip never
 * names something the agent is not told.
 */
export function usePageContextLabel(): PageContextLabel | null {
  const location = useLocation();
  const queryClient = useQueryClient();
  return useMemo(() => {
    const context = derivePageContext(location.pathname, queryClient);
    return pageContextLabel(context, (kind, id) => {
      const root = kind === 'asset' ? 'assets' : kind === 'pipeline' ? 'pipelines' : 'collections';
      return cachedDisplayName(queryClient.getQueryData([root, 'detail', id]));
    });
    // The query string decides the search chip, so it is a dependency even though
    // `derivePageContext` reads it from `window.location`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.pathname, location.searchStr, queryClient]);
}

/**
 * ⌘I / Ctrl+I: ask the assistant from anywhere.
 *
 * - The chat panel is open: focus its composer.
 * - The dock shows on this page: focus the dock.
 * - Neither (the dock is hidden here, or turned off): open the panel.
 *
 * Fires while typing too, like ⌘K: a modified chord inserts nothing.
 */
export function useAgentPromptShortcut(): void {
  const chatOpen = useChatIsOpen();
  const dockVisible = useAgentDockVisible();
  const { openChat } = useChatActions();

  useGlobalShortcut({
    key: 'i',
    mod: true,
    allowInInput: true,
    description: 'Ask the assistant',
    handler: () => {
      if (chatOpen) {
        document
          .querySelector<HTMLTextAreaElement>('[data-onboarding="chat-panel"] textarea')
          ?.focus();
        return;
      }
      const dock = dockVisible ? document.getElementById(AGENT_DOCK_INPUT_ID) : null;
      if (dock) {
        dock.focus();
        return;
      }
      openChat();
    },
  });
}
