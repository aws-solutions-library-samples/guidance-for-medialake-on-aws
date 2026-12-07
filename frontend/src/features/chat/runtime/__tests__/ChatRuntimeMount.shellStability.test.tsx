/**
 * ChatRuntimeMount / ChatRuntimeProvider — the app shell must mount once.
 *
 * `children` here is the entire application. Rendering them bare until the
 * runtime config loads, then wrapping them in a provider (and again when the
 * first session runtime publishes), changes their ancestor chain and React
 * remounts the whole shell. Measured on a cold deep link: TopBar and the route
 * component mounted three times, and every in-flight query of the first mount
 * was aborted and re-issued.
 */
import { act, render } from '@testing-library/react';
import { useEffect } from 'react';
import { describe, expect, it, vi } from 'vitest';

let resolveConfig: (c: {
  region: string;
  runtimeArn: string;
  qualifier: string;
}) => void = () => {};
const readyCallbacks: Array<(id: string | null, rt: unknown) => void> = [];

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/auth/context/AuthContext', () => ({
  useAuth: () => ({ getAccessToken: () => Promise.resolve('tok') }),
}));
vi.mock('../../store', () => ({ useActiveSessionId: () => 's-1' }));
// A user who may use the assistant; the denied path is in ChatRuntimeMount.access.test.tsx.
vi.mock('../../hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => true }));
vi.mock('../../hooks/useContextPayload', () => ({ useContextPayload: () => () => ({}) }));
vi.mock('../../api/sessionsClient', () => ({
  getInterfaceAgentId: () => Promise.resolve('agent-1'),
  ensureSessionCreatedOnce: () => Promise.resolve('agent-1'),
  registerTurn: () => Promise.resolve('inv_test'),
}));
vi.mock('../useLiveSessions', () => ({
  useLiveSessions: () => ({ liveSessionIds: [], setSessionRunning: () => {} }),
}));
// A host that publishes a runtime object when asked, like the real one does on mount.
vi.mock('../SessionRuntimeHost', () => ({
  SessionRuntimeHost: (props: { onRuntimeReady: (id: string | null, rt: unknown) => void }) => {
    readyCallbacks.push(props.onRuntimeReady);
    return null;
  },
}));
vi.mock('@assistant-ui/react', () => ({
  AssistantRuntimeProvider: ({ children }: { children: unknown }) => children,
}));
vi.mock('@/config/awsConfig', () => ({
  loadAwsConfig: () =>
    new Promise((resolve) => {
      resolveConfig = (c) =>
        resolve({
          region: c.region,
          Agents: { interfaceAgentRuntimeArn: c.runtimeArn, interfaceAgentQualifier: c.qualifier },
        });
    }),
}));

import { ChatRuntimeMount } from '../ChatRuntimeMount';

const mounts: string[] = [];
function Shell() {
  useEffect(() => {
    mounts.push('mount');
    return () => {
      mounts.push('unmount');
    };
  }, []);
  return <div data-testid="shell" />;
}

describe('ChatRuntimeMount shell stability', () => {
  it('mounts the shell once across config load and the first runtime publish', async () => {
    render(
      <ChatRuntimeMount>
        <Shell />
      </ChatRuntimeMount>
    );
    await act(async () => {});
    expect(mounts).toEqual(['mount']);

    // Runtime config resolves → the provider tree appears.
    await act(async () => {
      resolveConfig({ region: 'r', runtimeArn: 'a', qualifier: 'q' });
    });
    expect(mounts).toEqual(['mount']);

    // The no-session host publishes its runtime → an active runtime exists.
    expect(readyCallbacks.length).toBeGreaterThan(0);
    await act(async () => {
      readyCallbacks[0](null, { id: 'rt' });
    });
    expect(mounts).toEqual(['mount']);
  });
});
