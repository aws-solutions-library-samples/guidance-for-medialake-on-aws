/**
 * ChatRuntimeMount asks for the interface agent only for a user who may use the assistant.
 *
 * A viewer with no agents:* grant used to call GET agents on every page load and get a 403
 * that the global error handler logged each time.
 */
import { act, render } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getInterfaceAgentId = vi.fn(() => Promise.resolve('agent-1'));
let allowed = false;

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/auth/context/AuthContext', () => ({
  useAuth: () => ({ getAccessToken: () => Promise.resolve('tok') }),
}));
vi.mock('../../store', () => ({ useActiveSessionId: () => 's-1' }));
vi.mock('../../hooks/useContextPayload', () => ({ useContextPayload: () => () => ({}) }));
vi.mock('../../hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => allowed }));
vi.mock('../../api/sessionsClient', () => ({ getInterfaceAgentId }));
vi.mock('../ChatRuntimeProvider', () => ({
  ChatRuntimeProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

import { ChatRuntimeMount } from '../ChatRuntimeMount';

beforeEach(() => getInterfaceAgentId.mockClear());

describe('ChatRuntimeMount access', () => {
  it('does not ask for the interface agent when the user may not use the assistant', async () => {
    allowed = false;
    render(
      <ChatRuntimeMount>
        <div />
      </ChatRuntimeMount>
    );
    await act(async () => {});
    expect(getInterfaceAgentId).not.toHaveBeenCalled();
  });

  it('asks for it when the user may', async () => {
    allowed = true;
    render(
      <ChatRuntimeMount>
        <div />
      </ChatRuntimeMount>
    );
    await act(async () => {});
    expect(getInterfaceAgentId).toHaveBeenCalledTimes(1);
  });
});
