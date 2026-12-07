/**
 * Sends the prompt dock's question into the conversation it started.
 *
 * Messages can only be sent from inside the assistant-ui provider, which lives in the chat
 * panel, so the dock parks the question in the store (`startConversation`) and this
 * component, rendered inside the thread, sends it once the thread is ready.
 *
 * - Sent exactly once: the prompt is TAKEN from the store before it is appended, so a second
 *   render or a StrictMode double effect finds nothing to send.
 * - Waits while the thread is still loading its history; appending first would put the
 *   question above messages that are about to arrive.
 * - When the chat cannot take a message (no model is allowed, so the composer is blocked),
 *   the text goes into the composer instead of being lost.
 */
import { useEffect } from 'react';
import { useAui, useAuiState } from '@assistant-ui/react';
import { logger } from '@/utils/logger';
import { getChatState, useChatActions, usePendingPrompt } from '../store/chatStore';

export interface PendingPromptSenderProps {
  /** The conversation on screen. The prompt is sent only into the one it was meant for. */
  sessionId: string | null;
  /** Set when the composer cannot send. The prompt is put in the composer instead. */
  blockedReason?: string;
  /** False while the chat's model options are still loading, so `blockedReason` is unknown. */
  optionsSettled: boolean;
}

export function PendingPromptSender({
  sessionId,
  blockedReason,
  optionsSettled,
}: PendingPromptSenderProps) {
  const aui = useAui();
  const pending = usePendingPrompt();
  const { takePendingPrompt } = useChatActions();
  const threadLoading = useAuiState((s) => s.thread.isLoading);
  const threadDisabled = useAuiState((s) => s.thread.isDisabled);

  const waiting =
    !sessionId || !pending || pending.sessionId !== sessionId || threadLoading || !optionsSettled;

  useEffect(() => {
    if (waiting || !sessionId) return;
    // Re-read the store: the effect can run after another instance already took the prompt.
    if (getChatState().pendingPrompt?.sessionId !== sessionId) return;
    const text = takePendingPrompt(sessionId);
    if (!text) return;
    if (blockedReason || threadDisabled) {
      aui.composer().setText(text);
      return;
    }
    try {
      aui.thread().append(text);
    } catch (error) {
      logger.warn('[Chat] Sending the prompt dock question failed; left it in the composer', {
        error: error instanceof Error ? error.message : String(error),
      });
      aui.composer().setText(text);
    }
  }, [waiting, sessionId, blockedReason, threadDisabled, takePendingPrompt, aui]);

  return null;
}
