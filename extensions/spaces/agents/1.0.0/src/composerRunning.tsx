/**
 * The open session's own run flag, for its row in the session list.
 *
 * The composer shows Stop while `thread.isRunning` is true (`AssistantThread.tsx`, the
 * `ThreadPrimitive.If running` pair in `Composer`). The server's run list shows the run only
 * about 8 s after Send, so the row reads this same flag and may only be raised to Running by
 * it. When the flag drops, the row goes back to what the server says.
 */
import { useEffect } from 'react';
import { useAuiState } from '@assistant-ui/react';

/**
 * True while the open thread has a run in flight; false where there is no thread to ask. The
 * catch is inside the selector, as in `ToolApprovalCard`'s `useThreadRunning`, so the hook is
 * called the same way on every render.
 */
export function useComposerRunning(): boolean {
  return useAuiState((s) => {
    try {
      return Boolean(s.thread.isRunning);
    } catch {
      return false;
    }
  });
}

/**
 * Renders nothing. Mounted inside the runtime of the open session, it reports that session's
 * id while its run is in flight and null otherwise. Unmounting (another session, leaving
 * Agents, sign-out, a tenant switch) reports null, so the flag cannot stick.
 */
export function ComposerRunningReporter({
  sessionId,
  onChange,
}: {
  sessionId: string;
  onChange: (runningSessionId: string | null) => void;
}) {
  const running = useComposerRunning();
  useEffect(() => {
    onChange(running ? sessionId : null);
    return () => onChange(null);
  }, [running, sessionId, onChange]);
  return null;
}
