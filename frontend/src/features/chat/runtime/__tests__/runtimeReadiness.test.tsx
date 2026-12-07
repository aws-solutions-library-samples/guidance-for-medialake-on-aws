/**
 * Opening /chat/$sessionId directly rendered the thread in the
 * render before any session runtime was published, so assistant-ui threw
 * "requires an AuiProvider" and the page showed "ExpandedChat Error".
 * Readiness also needs a published session runtime (main's ChatRuntimeBoundary
 * reads the same one).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook } from '@testing-library/react';

const active = vi.hoisted(() => ({ runtime: null as unknown }));
vi.mock('../ChatRuntimeProvider', () => ({
  useActiveChatRuntime: () => active.runtime,
}));

import { ChatAgentContext, useChatRuntimeStatus } from '../ChatAgentContext';

const agent = { agentId: 'a-1', runtimeReady: true, runtimeConfigured: true };
const wrapper = ({ children }: { children: React.ReactNode }) => (
  <ChatAgentContext.Provider value={agent}>{children}</ChatAgentContext.Provider>
);

describe('useChatRuntimeStatus', () => {
  beforeEach(() => {
    active.runtime = null;
  });

  it('is not ready while no session runtime is published', () => {
    const { result } = renderHook(() => useChatRuntimeStatus(), { wrapper });
    expect(result.current.ready).toBe(false);
  });

  it('is ready once the agent resolved and a runtime is published', () => {
    active.runtime = {};
    const { result } = renderHook(() => useChatRuntimeStatus(), { wrapper });
    expect(result.current.ready).toBe(true);
  });
});
