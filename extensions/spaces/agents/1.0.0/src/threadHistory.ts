/**
 * The conversation the tabs are rebuilt from.
 *
 * The runtime restores a session's stored history into the thread when the session opens, and
 * live turns append to it, so the thread's messages are the history. Only the part the tab
 * rules read is kept: who spoke, and each tool call's id, name, arguments and answer.
 */
import type { HistoryCall, HistoryMessage } from './tabRules';

/** The subset of an assistant-ui thread message this module reads. */
export interface ThreadMessageLike {
  id: string;
  role: string;
  content: readonly {
    type: string;
    text?: string;
    toolCallId?: string;
    toolName?: string;
    args?: unknown;
    result?: unknown;
  }[];
}

export function historyFromThread(messages: readonly ThreadMessageLike[]): HistoryMessage[] {
  const out: HistoryMessage[] = [];
  for (const message of messages) {
    if (message.role !== 'user' && message.role !== 'assistant') continue;
    const calls: HistoryCall[] = [];
    if (message.role === 'assistant' && Array.isArray(message.content)) {
      for (const part of message.content) {
        if (part.type !== 'tool-call' || !part.toolCallId || !part.toolName) continue;
        const args =
          typeof part.args === 'object' && part.args !== null && !Array.isArray(part.args)
            ? (part.args as Record<string, unknown>)
            : {};
        calls.push({
          id: part.toolCallId,
          name: part.toolName,
          args,
          result: part.result,
        });
      }
    }
    out.push({ id: message.id, role: message.role, calls });
  }
  return out;
}
