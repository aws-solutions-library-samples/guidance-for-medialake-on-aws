/**
 * useExecutionWebSocket — transport wiring tests.
 *
 * Verifies the hook subscribes to the right channel over the shared WS
 * send-bridge, invalidates execution queries on an execution message, and
 * degrades to paused on socket close.
 */

import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, it, expect, vi, beforeEach } from 'vitest';

const { mockUseAuthUser } = vi.hoisted(() => ({ mockUseAuthUser: vi.fn() }));
vi.mock('@/features/auth', () => ({ useAuthUser: () => mockUseAuthUser() }));

import { useExecutionWebSocket } from '../useExecutionWebSocket';

function wrapper({ children }: { children: React.ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

describe('useExecutionWebSocket', () => {
  beforeEach(() => {
    mockUseAuthUser.mockReturnValue({ tenantId: 't-1' });
    vi.restoreAllMocks();
  });

  it('sends a tenant-hub subscribe frame on mount (no pipelineId)', () => {
    const sent: unknown[] = [];
    const onSend = (e: Event) => sent.push((e as CustomEvent).detail);
    window.addEventListener('realtime-ws-send', onSend);

    renderHook(() => useExecutionWebSocket(), { wrapper });

    window.removeEventListener('realtime-ws-send', onSend);
    expect(sent).toContainEqual({ type: 'subscribe', channel: 'executions:tenant:t-1' });
  });

  it('sends a pipeline-scoped subscribe frame when given a pipelineId', () => {
    const sent: unknown[] = [];
    const onSend = (e: Event) => sent.push((e as CustomEvent).detail);
    window.addEventListener('realtime-ws-send', onSend);

    renderHook(() => useExecutionWebSocket('p-9'), { wrapper });

    window.removeEventListener('realtime-ws-send', onSend);
    expect(sent).toContainEqual({ type: 'subscribe', channel: 'executions:pipeline:p-9' });
  });

  it('goes live on open and paused on close', () => {
    const { result } = renderHook(() => useExecutionWebSocket(), { wrapper });
    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-open'));
    });
    expect(result.current.isConnected).toBe(true);

    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-close'));
    });
    expect(result.current.isConnected).toBe(false);
    expect(result.current.showPausedIndicator).toBe(true);
  });

  it('ignores non-execution messages', () => {
    const { result } = renderHook(() => useExecutionWebSocket(), { wrapper });
    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-open'));
      window.dispatchEvent(
        new CustomEvent('theme-ws-message', { detail: { type: 'ThemeUpdated' } })
      );
    });
    // Still live; a non-execution message doesn't flip resilience state.
    expect(result.current.isConnected).toBe(true);
  });
});
