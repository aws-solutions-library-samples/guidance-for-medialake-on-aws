/**
 * A session's runtime host makes its turn controller reachable by Stop while it is mounted,
 * and releases it on unmount (another session evicted, sign-out, a tenant switch).
 */
import { render } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const register = vi.hoisted(() => vi.fn());
const undo = vi.hoisted(() => vi.fn());
vi.mock('../turnController', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../turnController')>()),
  registerTurnController: (...args: unknown[]) => {
    register(...args);
    return undo;
  },
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/features/auth/context/AuthContext', () => ({
  useAuth: () => ({ getAccessToken: () => Promise.resolve('tok') }),
}));
vi.mock('@assistant-ui/react-ag-ui', () => ({ useAgUiRuntime: () => ({}) }));
vi.mock('@assistant-ui/react', () => ({
  AssistantRuntimeProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('../ChatRunNotifier', () => ({ ChatRunNotifier: () => null }));
vi.mock('../FrontendToolsHost', () => ({ FrontendTools: () => null }));

import { SessionRuntimeHost } from '../SessionRuntimeHost';

describe('SessionRuntimeHost and Stop', () => {
  it('registers its controller under its session id, and releases it on unmount', () => {
    const view = render(<SessionRuntimeHost sessionId="s-1" onRuntimeReady={vi.fn()} />);
    expect(register).toHaveBeenCalledTimes(1);
    expect(register.mock.calls[0][0]).toBe('s-1');
    expect(typeof (register.mock.calls[0][1] as { stop?: unknown }).stop).toBe('function');
    expect(undo).not.toHaveBeenCalled();
    view.unmount();
    expect(undo).toHaveBeenCalledTimes(1);
  });

  it('the no-session host registers nothing', () => {
    register.mockClear();
    render(<SessionRuntimeHost sessionId={null} onRuntimeReady={vi.fn()} />);
    expect(register).not.toHaveBeenCalled();
  });
});
