/**
 * The active session's conversation, read from its assistant-ui thread, in the shape the tab
 * rules read. Must render inside the chat runtime boundary.
 */
import { useMemo } from 'react';
import { useAuiState } from '@assistant-ui/react';
import { historyFromThread, type ThreadMessageLike } from './threadHistory';
import type { HistoryMessage } from './tabRules';

export function useThreadHistory(): {
  history: HistoryMessage[];
  ready: boolean;
} {
  const messages = useAuiState((s) => s.thread.messages) as unknown as readonly ThreadMessageLike[];
  const loading = useAuiState((s) => s.thread.isLoading);
  const history = useMemo(() => historyFromThread(messages ?? []), [messages]);
  return { history, ready: !loading };
}
