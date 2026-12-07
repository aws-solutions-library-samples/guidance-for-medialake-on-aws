/**
 * AgentPromptDock — "Ask the assistant" at the bottom of the page.
 *
 * Typing a question and pressing Enter starts a NEW conversation, opens the chat panel on it
 * and sends the question there (`startConversation` + `PendingPromptSender`). The box
 * supports the chat's `#` mentions (the same contract-driven composer the mention grammar
 * defines), names the page it will ask about, and shows the ⌘I / Ctrl+I shortcut.
 *
 * Shown on ordinary pages only: never with the chat panel open, on full-screen tools, when
 * the environment has no assistant, or when the user turned it off (`showAgentDock`).
 */
import { useEffect, useState, type CSSProperties } from 'react';
import { clsx } from 'clsx';
import { EyeOff, Sparkles, X } from 'lucide-react';
import { useLocation } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { Kbd } from '@/shared/components/ui/primitives/Kbd';
import { Tooltip, toast } from '@/config/design-system';
import { modShortcutLabel } from '@/shared/utils/platform';
import { MentionComposer } from '../components/MentionComposer';
import { useChatActions } from '../store';
import { useAgentDockToggle } from './useAgentDockToggle';
import {
  AGENT_DOCK_INPUT_ID,
  useAgentDockVisible,
  useAgentPromptShortcut,
  usePageContextLabel,
} from './useAgentDock';
import type { PageContextLabel } from './dockRules';

export interface AgentPromptDockProps {
  /**
   * The main column's side offsets (the left rail and sidebars, the open bin panel), so the
   * dock centres on the content rather than the window.
   */
  inset: Pick<CSSProperties, 'marginLeft' | 'marginRight'>;
}

function contextText(
  label: PageContextLabel,
  t: (key: string, vars?: Record<string, unknown>) => string
): string {
  if (label.kind === 'search') return t('DOCK.CONTEXT_SEARCH', { query: label.query });
  if (label.name) return t('DOCK.CONTEXT_NAMED', { name: label.name });
  return t(`DOCK.CONTEXT_${label.kind.toUpperCase()}`);
}

export function AgentPromptDock({ inset }: AgentPromptDockProps) {
  const { t } = useI18n('chat');
  const visible = useAgentDockVisible();
  const { hide } = useAgentDockToggle();
  const { startConversation } = useChatActions();
  const context = usePageContextLabel();
  const { pathname } = useLocation();

  const [value, setValue] = useState('');
  const [starting, setStarting] = useState(false);
  // The user removed the context chip. It comes back on the next page.
  const [contextRemoved, setContextRemoved] = useState(false);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- a new page is a new subject
    setContextRemoved(false);
  }, [pathname]);

  if (!visible) return null;

  const shortcut = modShortcutLabel('i');
  const showContext = context !== null && !contextRemoved;

  const send = async (text: string, mentions: Parameters<typeof startConversation>[1]) => {
    if (starting) return;
    setStarting(true);
    const started = await startConversation(text, {
      ...mentions,
      omitPageContext: context !== null && contextRemoved,
    });
    setStarting(false);
    if (started) {
      setValue('');
    } else {
      toast.error(t('DOCK.START_FAILED'));
    }
  };

  return (
    <div
      className="pointer-events-none fixed bottom-4 z-[16] hidden justify-center px-4 sm:flex sm:px-20"
      style={{ left: inset.marginLeft, right: inset.marginRight }}
      data-testid="agent-prompt-dock"
    >
      <div
        role="search"
        aria-label={t('DOCK.LABEL')}
        className={clsx(
          'pointer-events-auto w-full max-w-2xl rounded-2xl border px-3 pb-2 pt-2 shadow-xl',
          // Opaque and WITHOUT its own backdrop filter: an element with backdrop-filter is
          // the backdrop root of its children, so the # mention list (which rises above
          // the box) could not blur the page behind it and read as see-through.
          'border-[var(--surface-border)] bg-[var(--color-surface)]',
          'focus-within:border-[var(--color-primary)]/60'
        )}
      >
        {showContext && (
          <div className="mb-1.5 flex items-center gap-1 px-1">
            <span
              className="inline-flex max-w-full items-center gap-1 truncate rounded-full bg-[var(--color-primary)]/10 px-2 py-0.5 text-[11px] text-[var(--color-primary)]"
              data-testid="agent-prompt-dock-context"
            >
              <span className="truncate">{contextText(context, t)}</span>
              <button
                type="button"
                onClick={() => setContextRemoved(true)}
                aria-label={t('DOCK.CONTEXT_REMOVE')}
                className="shrink-0 rounded-full p-0.5 hover:bg-[var(--color-primary)]/15"
              >
                <X className="h-3 w-3" aria-hidden />
              </button>
            </span>
          </div>
        )}
        <MentionComposer
          value={value}
          onValueChange={setValue}
          onSend={(text, resolved) => void send(text, { mentions: resolved })}
          onEscape={() => {
            if (value) setValue('');
            else (document.activeElement as HTMLElement | null)?.blur();
          }}
          busy={starting}
          inputId={AGENT_DOCK_INPUT_ID}
          placeholder={t('DOCK.PLACEHOLDER')}
          // The row is bottom-aligned so the icons stay by the last line as the text wraps.
          // Every part is 40px tall on one line (the send button's height), and the icons
          // sit centred in 40px slots, so they all share the text's centre line.
          leading={
            <span className="flex h-10 shrink-0 items-center">
              <Sparkles className="ml-1 h-4 w-4 text-[var(--color-primary)]" aria-hidden />
            </span>
          }
          inputClassName="max-h-32 min-h-[2.5rem] flex-1 resize-none bg-transparent px-1 py-2.5 text-sm text-[var(--color-text)] outline-none placeholder:text-[var(--color-text-tertiary)]"
          trailing={
            <span className="flex h-10 shrink-0 items-center gap-1">
              <Kbd className="opacity-70" aria-label={t('DOCK.SHORTCUT', { shortcut })}>
                {shortcut}
              </Kbd>
              <Tooltip content={t('DOCK.HIDE_HINT', { shortcut, palette: modShortcutLabel('k') })}>
                <button
                  type="button"
                  onClick={hide}
                  aria-label={t('DOCK.HIDE')}
                  data-testid="agent-prompt-dock-hide"
                  className="rounded-md p-1 text-[var(--color-text-tertiary)] hover:bg-[var(--surface-bg-hover)] hover:text-[var(--color-text)]"
                >
                  <EyeOff className="h-3.5 w-3.5" aria-hidden />
                </button>
              </Tooltip>
            </span>
          }
        />
      </div>
    </div>
  );
}

/**
 * Room at the end of the page for the dock, so the last row of content can scroll clear of
 * it. Rendered inside `<main>`; takes no space while the dock is hidden.
 */
export function AgentPromptDockSpacer() {
  const visible = useAgentDockVisible();
  if (!visible) return null;
  return (
    <div aria-hidden className="hidden h-24 sm:block" data-testid="agent-prompt-dock-spacer" />
  );
}

/** Registers ⌘I / Ctrl+I. Mounted once in the shell, whether or not the dock shows. */
export function AgentPromptShortcut() {
  useAgentPromptShortcut();
  return null;
}
