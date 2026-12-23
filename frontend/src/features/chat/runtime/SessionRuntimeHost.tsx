/**
 * SessionRuntimeHost — owns the AG-UI runtime for exactly ONE chat session.
 *
 * Renders no UI. Its job is to keep a session's runtime (and therefore its
 * message repository and any in-flight run) alive independently of whether that
 * session is the one currently on screen, and to publish the runtime upwards so
 * the active session's runtime can be provided to the app.
 *
 * Why a component rather than a loop in the provider: `useAgUiRuntime` is a
 * hook, so it cannot be called a variable number of times. Mounting one host
 * component per live session gives each session its own hook instance, keyed by
 * session id, which React keeps stable across re-renders.
 *
 * Each host also carries its own ChatRunNotifier, inside its own runtime
 * context, so a run that finishes while the user is looking at another session
 * still raises that session's completion notification.
 */
import { useEffect, useMemo } from 'react';
import { AssistantRuntimeProvider } from '@assistant-ui/react';
import { useAgUiRuntime, type AgUiAssistantRuntime } from '@assistant-ui/react-ag-ui';
import { useAuth } from '@/features/auth/context/AuthContext';
import { logger } from '@/utils/logger';
import { api } from '@/shared/api';
import { MediaLakeAgUiAgent } from './MediaLakeAgUiAgent';
import { createTurnController, registerTurnController } from './turnController';
import { createClientTimings } from './clientTimings';
import { setResolvedModel } from '../composer/resolvedModels';
import { ChatRunNotifier } from './ChatRunNotifier';
import { FrontendTools } from './FrontendToolsHost';
import { loadSessionHistory } from './sessionHistory';

export interface SessionRuntimeHostProps {
  /**
   * The chat session this host owns. `null` is the fallback host used before a
   * conversation is selected; it loads no history.
   */
  sessionId: string | null;
  /** Supplies the per-run forwardedProps (context payload + user token). */
  getForwardedProps?: (threadId?: string) => Record<string, unknown>;
  onError?: (error: Error) => void;
  /** Publishes this session's runtime so the active one can be provided. */
  onRuntimeReady: (sessionId: string | null, runtime: AgUiAssistantRuntime) => void;
  /** Releases this session's runtime when the host unmounts (session evicted). */
  onRuntimeReleased?: (sessionId: string | null) => void;
  /** Reports run start/end so a streaming session is not evicted. */
  onRunningChange?: (sessionId: string, running: boolean) => void;
}

export function SessionRuntimeHost({
  sessionId,
  getForwardedProps,
  onError,
  onRuntimeReady,
  onRuntimeReleased,
  onRunningChange,
}: SessionRuntimeHostProps) {
  const { getAccessToken } = useAuth();

  // One agent per session, bound to that session's id for the lifetime of the
  // host. Unlike the previous single-runtime design, this never gets re-pointed
  // at a different session.
  // One turn controller and one agent per session. The controller starts,
  // resumes or cancels the Fabric run; the agent opens the stream it names.
  const controller = useMemo(
    () => (sessionId ? createTurnController({ sessionId }) : null),
    [sessionId]
  );
  const timings = useMemo(() => createClientTimings(), []);
  // The composer's Stop reaches this session's controller by its session id.
  useEffect(
    () => (sessionId && controller ? registerTurnController(sessionId, controller) : undefined),
    [sessionId, controller]
  );

  const agent = useMemo(
    () =>
      new MediaLakeAgUiAgent({
        threadId: sessionId ?? undefined,
        getAccessToken: () => getAccessToken(false),
        getForwardedProps,
        beginRun: async (input, signal) => {
          if (!controller) throw new Error('Choose or start a conversation first.');
          const start = await controller.beginRun(input, signal);
          timings.begin(start.runId);
          if (sessionId) setResolvedModel(sessionId, start.resolved?.modelProfileId);
          return start;
        },
        onRunFinished: (runId, outcome) => controller?.onRunFinished(runId, outcome),
        loadApproval: async (actionId) => {
          const { data } = await api.get<{ data: Record<string, unknown> }>(
            `agents/actions/${encodeURIComponent(actionId)}`
          );
          return { type: 'media.approval', payload: data };
        },
      }),
    // getAccessToken is stable from the auth context.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [sessionId, getForwardedProps, controller, timings]
  );

  const agUiRuntime = useAgUiRuntime({
    agent,
    showThinking: true,
    // Restore this session's prior messages once, on mount. The runtime
    // persists new turns itself (Strands session), so append is a no-op —
    // load-only restore.
    adapters: {
      history: {
        load: () => loadSessionHistory(sessionId),
        async append() {
          // AgentCore Memory persists both sides of each turn via the runtime's
          // Strands session — nothing to persist client-side.
        },
      },
    },
    onError: (e) => {
      logger.error('[Chat] AG-UI runtime error', { sessionId, error: e });
      onError?.(e);
    },
  });

  useEffect(() => {
    onRuntimeReady(sessionId, agUiRuntime);
    // Tied to unmount rather than to the parent's live list, so the entry is
    // released exactly when the runtime it points at actually goes away.
    return () => onRuntimeReleased?.(sessionId);
  }, [sessionId, agUiRuntime, onRuntimeReady, onRuntimeReleased]);

  // Pin this session while a run is in flight so the retention policy cannot
  // evict it mid-stream. `onRunFinalized` covers success, error and abort.
  useEffect(() => {
    if (!sessionId || !onRunningChange) return;
    const subscription = agent.subscribe({
      onRunStartedEvent: () => onRunningChange(sessionId, true),
      onTextMessageContentEvent: () => timings.firstToken(),
      onRunFinalized: () => {
        onRunningChange(sessionId, false);
        timings.send();
      },
      onRunFailed: () => {
        onRunningChange(sessionId, false);
        timings.send();
      },
    });
    return () => {
      subscription.unsubscribe();
      // Releasing the pin on unmount prevents a run whose end event never
      // arrives (dropped connection) from pinning the session forever.
      onRunningChange(sessionId, false);
    };
  }, [agent, sessionId, onRunningChange, timings]);

  // Deliberately renders no children beyond the notifier. The app shell must
  // live in ONE provider whose runtime prop is swapped (see
  // ChatRuntimeProvider): re-parenting it into whichever host is active would
  // unmount and remount the entire application on every conversation switch.
  return (
    <AssistantRuntimeProvider runtime={agUiRuntime}>
      <ChatRunNotifier sessionId={sessionId} agent={agent} />
      {/* Tools the open page runs for the agent (the pipeline canvas). */}
      <FrontendTools />
    </AssistantRuntimeProvider>
  );
}
