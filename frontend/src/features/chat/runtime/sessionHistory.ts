/**
 * Loads a chat session's prior messages into an assistant-ui message repository.
 *
 * Extracted from ChatRuntimeProvider so that each session's own runtime can
 * restore its own transcript on mount (see SessionRuntimeHost). Previously a
 * single runtime was re-pointed at each session in turn, which required
 * imperatively clearing and re-importing messages on every switch.
 */
import { ExportedMessageRepository } from '@assistant-ui/react';
import { fromAgUiMessages } from '@assistant-ui/react-ag-ui';
import { logger } from '@/utils/logger';
import { loadAgUiHistory, type AgUiHistoryMessage } from '../api/sessionsClient';
import { ML_PART_EVENT_NAME } from '../parts/mlPartEvent';
import { getChatState } from '../store/chatStore';

type Restored = ReturnType<typeof fromAgUiMessages>[number];

/**
 * Each stored media.generated part becomes the `ml.part` data part the
 * live stream would have produced, ahead of the message's text (the runtime
 * streams it right after the tool result).
 */
export function withStoredParts(
  restored: Restored[],
  history: readonly AgUiHistoryMessage[]
): Restored[] {
  const byId = new Map<
    string,
    NonNullable<Extract<AgUiHistoryMessage, { mlParts?: unknown }>['mlParts']>
  >();
  for (const m of history) {
    if ('mlParts' in m && m.mlParts && m.mlParts.length > 0) byId.set(m.id, m.mlParts);
  }
  if (byId.size === 0) return restored;
  return restored.map((message) => {
    const parts = message.id ? byId.get(message.id) : undefined;
    if (!parts || message.role !== 'assistant') return message;
    const dataParts = parts.map((p) => ({
      type: 'data' as const,
      name: ML_PART_EVENT_NAME,
      data: p,
    }));
    const existing = Array.isArray(message.content)
      ? message.content
      : typeof message.content === 'string' && message.content
        ? [{ type: 'text' as const, text: message.content }]
        : [];
    return { ...message, content: [...dataParts, ...existing] } as Restored;
  });
}

/** The result a restored tool call gets when the transcript stored none. */
export const RESTORED_TOOL_RESULT = 'Restored from an earlier visit to this chat; not run again.';

/**
 * Gives every restored tool call that has no stored result a placeholder one, so the
 * transcript replays as history and never runs a tool again.
 *
 * A call without a result is what a stalled turn leaves behind: the browser applied a
 * `canvas_apply_edits` call, but the continuation run that would have stored its result
 * never finished. assistant-ui runs a frontend tool for any call it sees without a
 * result, and treats restored calls as history only when it observes them while the
 * thread is loading. The runtime applies the loaded messages and clears its loading
 * flag in the same task, so React renders them once, already marked as loaded, and the
 * tools run again. The canvas then got every node a second time, and the second result
 * started a continuation run. A restored call is never one this page still owes an
 * answer: a frontend call is answered by the page that received it, in its live run.
 */
export function withSettledToolCalls(restored: Restored[]): Restored[] {
  return restored.map((message) => {
    if (message.role !== 'assistant' || !Array.isArray(message.content)) return message;
    let settled = false;
    const content = message.content.map((part) => {
      if (part.type !== 'tool-call' || part.result !== undefined) return part;
      settled = true;
      return { ...part, result: RESTORED_TOOL_RESULT };
    });
    return settled ? ({ ...message, content } as Restored) : message;
  });
}

/**
 * Restore `sessionId`'s transcript from AgentCore Memory.
 *
 * Never rejects: a session with no restorable history yields an empty
 * repository, because a failed restore must not prevent the session from being
 * usable for new turns.
 */
export async function loadSessionHistory(sessionId: string | null) {
  if (!sessionId) return ExportedMessageRepository.fromArray([]);
  // Made in this page and not sent in yet: the server has no history (it would answer 404).
  if (getChatState().localOnly[sessionId] !== undefined) {
    return ExportedMessageRepository.fromArray([]);
  }
  try {
    const agUiMessages = await loadAgUiHistory(sessionId);
    return ExportedMessageRepository.fromArray(
      withSettledToolCalls(withStoredParts(fromAgUiMessages(agUiMessages), agUiMessages))
    );
  } catch (e) {
    // A brand-new session may not be registered server-side yet (the runtime
    // mounts as soon as the session is created, registration is in flight).
    // There is no history to restore in that case, so treat NOT_FOUND as
    // "empty" rather than an error.
    const status = (e as { status?: number })?.status;
    const code = (e as { code?: string })?.code;
    if (status === 404 || code === 'NOT_FOUND') {
      logger.debug('[Chat] No stored history for session yet', { sessionId });
    } else {
      logger.error('[Chat] Failed to load thread history', { sessionId, error: e });
    }
    return ExportedMessageRepository.fromArray([]);
  }
}
