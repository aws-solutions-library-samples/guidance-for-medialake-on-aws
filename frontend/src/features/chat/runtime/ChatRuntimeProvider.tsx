/**
 * ChatRuntimeProvider — wires a PER-SESSION AG-UI runtime for the interface agent.
 *
 * Replaces the bespoke streaming hook (`useInterfaceAgentChat`) + global-slot
 * store: `useAgUiRuntime` owns message/thread state, streaming, cancellation,
 * branching, edit/regenerate, and interrupts. The `MediaLakeAgUiAgent` carries
 * our Cognito JWT + AgentCore session header.
 *
 * Sessions are ISOLATED. Every live session gets its own runtime, agent and
 * message repository via a SessionRuntimeHost; this component keeps a registry
 * of them and provides the ACTIVE one to the app. Previously a single runtime
 * was re-pointed at each session in turn, sharing one message repository, so a
 * run that was still streaming when the user switched conversations kept
 * appending into whatever transcript was now on screen — sessions wrote over
 * each other. With a runtime per session a background run lands in its own
 * transcript, and switching away and back no longer discards local state.
 *
 * The active chat session id is that runtime's AG-UI `threadId`. Context
 * Payload rides on the run input's `forwardedProps` (attached by the composer
 * send path).
 */
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';
import { AssistantRuntimeProvider } from '@assistant-ui/react';
import { type AgUiAssistantRuntime } from '@assistant-ui/react-ag-ui';
import { SessionRuntimeHost } from './SessionRuntimeHost';
import { useLiveSessions } from './useLiveSessions';

/** Registry key for the fallback host used before a conversation is selected. */
const NO_SESSION_KEY = '\u0000no-session';

const registryKey = (sessionId: string | null) => sessionId ?? NO_SESSION_KEY;

interface ChatRuntimeProviderProps {
  /** The active chat session id → AG-UI threadId. */
  threadId: string | null;
  /** False until the interface agent is known; chat then renders no runtime. */
  enabled: boolean;
  onError?: (error: Error) => void;
  /** Supplies the per-run forwardedProps (context payload + user token). */
  getForwardedProps?: (threadId?: string) => Record<string, unknown>;
  children: ReactNode;
}

/**
 * Mounts one runtime host per live session and provides the active session's
 * runtime. Each run's stream target comes from its RunStart, so no runtime
 * config is loaded here.
 */
export function ChatRuntimeProvider({
  threadId,
  enabled,
  onError,
  getForwardedProps,
  children,
}: ChatRuntimeProviderProps) {
  const { liveSessionIds, setSessionRunning } = useLiveSessions(threadId);

  // sessionId -> that session's runtime, published by its host on mount.
  const [runtimes, setRuntimes] = useState<ReadonlyMap<string, AgUiAssistantRuntime>>(
    () => new Map()
  );

  const handleRuntimeReady = useCallback(
    (sessionId: string | null, sessionRuntime: AgUiAssistantRuntime) => {
      setRuntimes((prev) => {
        const key = registryKey(sessionId);
        if (prev.get(key) === sessionRuntime) return prev;
        const next = new Map(prev);
        next.set(key, sessionRuntime);
        return next;
      });
    },
    []
  );

  const handleRuntimeReleased = useCallback((sessionId: string | null) => {
    setRuntimes((prev) => {
      const key = registryKey(sessionId);
      if (!prev.has(key)) return prev;
      const next = new Map(prev);
      next.delete(key);
      return next;
    });
  }, []);

  // The hosts to mount: every live session, plus a fallback with no session so
  // there is always a runtime to provide (the panel opens on the session list,
  // before any conversation is selected).
  const hostSessionIds = useMemo<readonly (string | null)[]>(
    () => [null, ...liveSessionIds],
    [liveSessionIds]
  );

  // Falls back to the no-session runtime for the render in which a newly live
  // session's host has not yet published its own. Null until the agent resolves
  // (no agent to build) and until the first host has published.
  const activeRuntime =
    (enabled && (runtimes.get(registryKey(threadId)) ?? runtimes.get(NO_SESSION_KEY))) || null;

  // `children` is the entire app shell, so its ancestor chain must not change:
  // wrapping it in a provider only once a runtime exists (or re-parenting it per
  // session) unmounts and remounts the whole application. The runtime is published
  // through a context whose provider is always present; the assistant-ui provider
  // sits at the chat view (ChatRuntimeBoundary), where remounting is cheap.
  return (
    <>
      {enabled
        ? hostSessionIds.map((sessionId) => (
            <SessionRuntimeHost
              key={registryKey(sessionId)}
              sessionId={sessionId}
              getForwardedProps={getForwardedProps}
              onError={onError}
              onRuntimeReady={handleRuntimeReady}
              onRuntimeReleased={handleRuntimeReleased}
              onRunningChange={setSessionRunning}
            />
          ))
        : null}
      <ActiveChatRuntimeContext.Provider value={activeRuntime}>
        {children}
      </ActiveChatRuntimeContext.Provider>
    </>
  );
}

/** The active session's runtime, or null before the config / first host resolves. */
const ActiveChatRuntimeContext = createContext<AgUiAssistantRuntime | null>(null);

/** The active session's runtime from context (null until one exists). */
export function useActiveChatRuntime(): AgUiAssistantRuntime | null {
  return useContext(ActiveChatRuntimeContext);
}

/**
 * Provides the active runtime to assistant-ui consumers. Mount this around the
 * chat view, not the app shell: it changes shape when the first runtime appears,
 * which remounts its subtree. `fallback` renders while no runtime exists.
 */
export function ChatRuntimeBoundary({
  children,
  fallback = null,
}: {
  children: ReactNode;
  fallback?: ReactNode;
}) {
  const runtime = useActiveChatRuntime();
  if (!runtime) return <>{fallback}</>;
  return <AssistantRuntimeProvider runtime={runtime}>{children}</AssistantRuntimeProvider>;
}
