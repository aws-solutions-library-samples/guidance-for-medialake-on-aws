/**
 * ChatRuntimeMount — owns the agent run lifecycle at the application shell.
 *
 * Mounted ABOVE the chat panel and the router outlet, so the AG-UI runtime (and
 * therefore an in-flight agent run) is independent of whether the chat panel is
 * open, which view it shows, or which route the user is on. The chat panel is
 * just a subscriber: navigating away or closing the panel must not cancel the
 * agent's work.
 *
 * Previously the runtime lived inside the panel, so leaving the conversation (or
 * closing the panel) tore down the client stream mid-run. The run kept going
 * server-side but the browser never saw its completion, so the answer appeared
 * to vanish and completion notifications never fired.
 *
 * Re-keyed on the active session id: switching conversations must start a fresh
 * thread rather than leave the runtime bound to the previous one.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { logger } from '@/utils/logger';
import { useAuth } from '@/features/auth/context/AuthContext';
import { useContextPayload } from '../hooks/useContextPayload';
import { ChatRuntimeProvider } from './ChatRuntimeProvider';
import { useActiveSessionId } from '../store';
import { takeRunContext } from '../store/runContext';
import { ChatAgentContext } from './ChatAgentContext';
import { useCanUseAssistant } from '../hooks/useCanUseAssistant';

export function ChatRuntimeMount({ children }: { children: ReactNode }) {
  const [fetchedAgentLoaded, setAgentLoaded] = useState(false);
  const [fetchedAgentId, setAgentId] = useState<string | undefined>(undefined);
  const { getAccessToken } = useAuth();
  const buildContextPayload = useContextPayload();
  const threadId = useActiveSessionId();
  const canUseAssistant = useCanUseAssistant();

  // Keep the latest access token in a ref so getForwardedProps (called
  // synchronously by the agent when building a run) can include it. AgentCore
  // consumes the Authorization header for inbound auth and does NOT forward it
  // to the container, so the token must ride in forwardedProps for the runtime
  // to resolve the real user (and thus the correct Memory actor for history).
  const tokenRef = useRef<string>('');
  useEffect(() => {
    let cancelled = false;
    const refresh = () => {
      void getAccessToken(false).then((tk) => {
        if (!cancelled) tokenRef.current = tk || '';
      });
    };
    refresh();
    const id = setInterval(refresh, 60_000);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [getAccessToken]);

  // The agent calls this lazily when it builds a run, so it must read the LATEST
  // payload builder — but its own identity must not track the builder's: that
  // builder changes on every asset-bin add/remove, and every mounted
  // SessionRuntimeHost keys its agent on this accessor. Read through a ref
  // (synced in an effect) so bin changes stop rebuilding every session's agent.
  const buildContextPayloadRef = useRef(buildContextPayload);
  useEffect(() => {
    buildContextPayloadRef.current = buildContextPayload;
  }, [buildContextPayload]);

  const getForwardedProps = useCallback((threadId?: string) => {
    let ctx: Record<string, unknown>;
    try {
      // What the user chose in the prompt dock rides on that conversation's first run only:
      // its resolved mentions, and no page context when they removed the chip.
      const choice = takeRunContext(threadId);
      ctx = buildContextPayloadRef.current(choice.mentions) as unknown as Record<string, unknown>;
      if (choice.omitPageContext) ctx = { ...ctx, activePageContext: null };
    } catch {
      ctx = {};
    }
    return { ...ctx, userAccessToken: tokenRef.current };
  }, []);

  // The interface agent id: the system-managed agent in the AgentList. The
  // stream target comes from each run's RunStart, so this is all chat needs to
  // be available (ISPEC "Chat stream target").
  // Not asked at all for a user who may not use the assistant: the call is a 403 for them,
  // and it ran on every page load.
  useEffect(() => {
    if (!canUseAssistant) return;
    let cancelled = false;
    void (async () => {
      try {
        const { getInterfaceAgentId } = await import('../api/sessionsClient');
        const id = await getInterfaceAgentId();
        if (!cancelled) setAgentId(id);
      } catch (e) {
        logger.error('[Chat] No interface agent is available', { error: e });
      } finally {
        if (!cancelled) setAgentLoaded(true);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [canUseAssistant]);

  // A user who may not use the assistant has no agent, and nothing left to load.
  const agentId = canUseAssistant ? fetchedAgentId : undefined;
  const agentLoaded = canUseAssistant ? fetchedAgentLoaded : true;

  const agentContext = useMemo(
    () => ({
      agentId,
      runtimeReady: !!agentId,
      runtimeConfigured: !agentLoaded || !!agentId,
    }),
    [agentId, agentLoaded]
  );

  // The same tree before and after the agent resolves: `children` is the entire
  // app shell, and rendering it bare first and inside the provider later changes
  // its ancestors, which remounts the whole application (measured: the shell
  // mounted three times on a cold load). ChatRuntimeProvider accepts enabled={false}
  // and simply hosts no sessions until one exists.
  return (
    <ChatAgentContext.Provider value={agentContext}>
      <ChatRuntimeProvider
        // Deliberately NOT keyed on the thread id, for the same reason: a key
        // change would unmount and remount the whole application on every
        // conversation switch — which showed up as the whole screen flashing.
        // ChatRuntimeProvider swaps the thread's messages in place instead.
        threadId={threadId}
        enabled={!!agentId}
        getForwardedProps={getForwardedProps}
      >
        {children}
      </ChatRuntimeProvider>
    </ChatAgentContext.Provider>
  );
}
