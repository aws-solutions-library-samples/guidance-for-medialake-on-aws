/**
 * The thread's composer: ComposerBox wired to the assistant-ui thread.
 *
 * A message sent here stages its mentions for THIS run only (`stageRunContext`), so a
 * follow-up in an open conversation carries its own `#` mentions. The run takes them in
 * `getForwardedProps` (`takeRunContext`), which also clears them; if the send throws they
 * are dropped here, so nothing stays parked for a later run.
 */
import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { useAui, useAuiState } from '@assistant-ui/react';
import { BookText } from 'lucide-react';

import { useI18n } from '@/i18n';
import { Tooltip } from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';

import { ComposerBox } from '../composer/ComposerBox';
import { UsePromptDialog } from '../composer/UsePromptDialog';
import { parseSlashPrompt } from '../composer/promptCommand';
import type { ResolvedReference } from '../mentions/types';
import { dropRunContext, stageRunContext } from '../store/runContext';
import { useActiveSessionId } from '../store';
import { getChatState } from '../store/chatStore';
import { stopServerRun } from '../runtime/turnController';
import { useAnyPendingConfirm } from '../runtime/toolConfirm';
import { registerComposerFocus } from '../runtime/composerFocus';
import type { ThreadDensity } from './ThreadParts';

export function ThreadComposer({
  blockedReason,
  toolbar,
  density,
}: {
  blockedReason?: string;
  toolbar?: ReactNode;
  density: ThreadDensity;
}) {
  const { t } = useI18n(['chat']);
  const aui = useAui();
  const blocked = Boolean(blockedReason);
  const sessionId = useActiveSessionId();
  const running = useAuiState((s) => s.thread.isRunning);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  // Answering a confirm card unmounts it and drops its focus to <body>: hand it to the text
  // box. A focus the person moved elsewhere in the meantime is left alone.
  const waitingCard = useAnyPendingConfirm();
  const hadWaitingCard = useRef(false);
  useEffect(() => {
    if (hadWaitingCard.current && !waitingCard) {
      const active = document.activeElement;
      if (!active || active === document.body) inputRef.current?.focus();
    }
    hadWaitingCard.current = waitingCard;
  }, [waitingCard]);
  // An answered approval card hands the focus here the same way (`composerFocus`).
  useEffect(() => registerComposerFocus(() => inputRef.current?.focus()), []);
  // The text lives in assistant-ui's composer, so what puts text there (the prompt dock's
  // question when no model is allowed) shows in this box.
  const value = useAuiState((s) => s.composer.text);

  const send = (text: string, mentions: ResolvedReference[]) => {
    // Always staged, also when empty: that clears a choice left over from an earlier send.
    if (sessionId) stageRunContext(sessionId, { mentions });
    try {
      aui.composer().setText(text);
      aui.composer().send();
      // Sent: the next launch must not reuse this conversation as an empty one.
      if (sessionId) getChatState().actions.noteSent(sessionId);
    } catch (error) {
      if (sessionId) dropRunContext(sessionId);
      logger.warn('[Chat] Sending the message failed; left it in the composer', {
        error: error instanceof Error ? error.message : String(error),
      });
    }
  };

  // Stop ends the stream here and cancels the run on the server (FE-10).
  const stop = () => {
    aui.thread().cancelRun();
    void stopServerRun(sessionId);
  };

  // `/prompt [words]` (Enter) or the book button opens the "Use a prompt" dialog;
  // confirming sends the directive as the next message. The text in the box is left as is.
  const [promptDialog, setPromptDialog] = useState<{ query: string } | null>(null);
  const sendDirective = (text: string) => {
    setPromptDialog(null);
    // A directive carries no mentions: clear any left staged, as a plain send does.
    if (sessionId) stageRunContext(sessionId, { mentions: [] });
    try {
      aui.thread().append(text);
      if (sessionId) getChatState().actions.noteSent(sessionId);
    } catch (error) {
      if (sessionId) dropRunContext(sessionId);
      logger.warn('[Chat] Sending the prompt directive failed', {
        error: error instanceof Error ? error.message : String(error),
      });
    }
  };
  const claimSlashPrompt = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key !== 'Enter' || e.shiftKey) return;
    const slash = parseSlashPrompt(e.currentTarget.value);
    if (!slash) return;
    // Claimed before the box's own Enter handling, so `/prompt` is never sent as a message.
    e.preventDefault();
    aui.composer().setText('');
    setPromptDialog(slash);
  };

  return (
    <>
      <ComposerBox
        value={value}
        onValueChange={(text) => aui.composer().setText(text)}
        send={send}
        running={running}
        onStop={stop}
        blockedReason={blockedReason}
        toolbar={
          <>
            <Tooltip content={t('chat:PROMPT.OPEN')}>
              <button
                type="button"
                disabled={blocked}
                onClick={() => setPromptDialog({ query: '' })}
                aria-label={t('chat:PROMPT.OPEN')}
                data-testid="composer-use-prompt"
                className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-variant)] hover:text-[var(--color-primary)] disabled:opacity-40"
              >
                <BookText aria-hidden="true" className="h-4 w-4" />
              </button>
            </Tooltip>
            {toolbar}
          </>
        }
        density={density}
        inputRef={inputRef}
        onKeyDown={claimSlashPrompt}
        autoFocus
      />
      {promptDialog && (
        <UsePromptDialog
          isOpen
          initialQuery={promptDialog.query}
          onClose={() => setPromptDialog(null)}
          onSend={sendDirective}
        />
      )}
    </>
  );
}
