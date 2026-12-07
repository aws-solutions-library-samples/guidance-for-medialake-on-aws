/**
 * Exposes the chat runtime's readiness and the resolved interface-agent id to
 * components under ChatRuntimeMount.
 *
 * The agent id is needed both for session registration (done by the mount) and
 * for the Chat Capability Registry fetch (done by the thread view). Readiness
 * matters because the mount renders the app shell before the AgentCore runtime
 * config resolves — the thread must not be rendered without a runtime in context.
 */
import { createContext, useContext } from 'react';
import { useActiveChatRuntime } from './ChatRuntimeProvider';

export interface ChatAgentContextValue {
  /** The interface agent id, undefined until resolved. */
  agentId: string | undefined;
  /** True once the runtime config resolved AND a runtime provider is mounted. */
  runtimeReady: boolean;
  /** False when the config resolved but the assistant is not configured here. */
  runtimeConfigured: boolean;
}

export const ChatAgentContext = createContext<ChatAgentContextValue>({
  agentId: undefined,
  runtimeReady: false,
  runtimeConfigured: true,
});

export function useChatAgentId(): string | undefined {
  return useContext(ChatAgentContext).agentId;
}

/**
 * Ready only once the agent is known AND a session runtime has been published:
 * the thread renders inside ChatRuntimeBoundary, which needs that runtime, or
 * assistant-ui throws (/chat/$sessionId).
 */
export function useChatRuntimeStatus(): { ready: boolean; configured: boolean } {
  const { runtimeReady, runtimeConfigured } = useContext(ChatAgentContext);
  const active = useActiveChatRuntime();
  return { ready: runtimeReady && active !== null, configured: runtimeConfigured };
}
