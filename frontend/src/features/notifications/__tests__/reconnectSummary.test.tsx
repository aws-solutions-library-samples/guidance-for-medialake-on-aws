/**
 * Offline-pickup summary on reconnect.
 *
 * While the notifications socket is down the user can miss live pushes, but the
 * backend router still PERSISTS those notifications to the center. When the
 * socket comes back the hook must refetch the authoritative unread summary
 * (list + count) via REST so the bell/center immediately reflect what
 * accumulated while offline — instead of waiting for the ~60s polling fallback.
 *
 * The very first connect after mount must NOT trigger this extra refetch (the
 * initial query already loaded current state).
 */
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';

import { useWebSocketNotifications } from '../hooks/useWebSocketNotifications';
import { notificationKeys } from '../api/keys';

/**
 * Minimal controllable WebSocket mock. Captures the instance so the test can
 * drive open/close, and lets us simulate a drop + reconnect.
 */
class MockWebSocket {
  static instances: MockWebSocket[] = [];
  static OPEN = 1;
  readyState = 0;
  onopen: (() => void) | null = null;
  onclose: ((e: { wasClean: boolean }) => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  sent: string[] = [];

  constructor(public url: string) {
    MockWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.readyState = 3;
  }

  simulateOpen() {
    this.readyState = MockWebSocket.OPEN;
    this.onopen?.();
  }

  simulateDrop() {
    this.readyState = 3;
    this.onclose?.({ wasClean: false });
  }
}

function makeWrapper(qc: QueryClient) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  };
}

describe('useWebSocketNotifications — offline-pickup summary on reconnect', () => {
  let originalWebSocket: typeof WebSocket;

  beforeEach(() => {
    MockWebSocket.instances = [];
    originalWebSocket = globalThis.WebSocket;
    // @ts-expect-error test double
    globalThis.WebSocket = MockWebSocket;
    vi.useFakeTimers();
  });

  afterEach(() => {
    globalThis.WebSocket = originalWebSocket;
    vi.useRealTimers();
  });

  it('does NOT refetch on the first connect, but DOES on reconnect', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');

    // Stable prop identities so the hook's connect effect doesn't churn and
    // spawn extra sockets (which would reset the reconnect-attempt counter).
    const getAccessToken = async () => 'token-abc';
    const options = {
      isAuthenticated: true,
      getAccessToken,
      wsEndpoint: 'wss://example.test/dev',
      userId: 'u-1',
    };

    renderHook(() => useWebSocketNotifications(options), { wrapper: makeWrapper(qc) });

    // Let the async connect() resolve and construct the socket.
    await act(async () => {
      await Promise.resolve();
    });

    const first = MockWebSocket.instances[0];
    expect(first).toBeDefined();

    // First open — initial connect. No offline-pickup refetch expected.
    await act(async () => {
      first.simulateOpen();
      await Promise.resolve();
    });
    const listKey = JSON.stringify(notificationKeys.lists());
    const firstConnectRefetches = invalidateSpy.mock.calls.filter(
      (c) => JSON.stringify((c[0] as { queryKey: unknown }).queryKey) === listKey
    );
    expect(firstConnectRefetches.length).toBe(0);

    // Simulate a dropped connection: onclose(wasClean:false) schedules a
    // reconnect, which bumps the reconnect-attempt counter so the next open is
    // treated as a reconnect (not the initial connect).
    await act(async () => {
      first.simulateDrop();
      await Promise.resolve();
    });

    // The reconnect timer fires and connect() reuses wsRef; drive the open on
    // the socket the hook is now holding. Its open happens with the
    // reconnect-attempt counter > 0 → offline-pickup refetch.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
    });
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    const reconnected = MockWebSocket.instances[MockWebSocket.instances.length - 1];
    expect(reconnected).toBeDefined();
    invalidateSpy.mockClear();

    await act(async () => {
      reconnected.simulateOpen();
      await Promise.resolve();
    });

    // Reconnect open — the offline-pickup summary refetch must fire for both
    // the list and the unread count.
    const afterReconnectListRefetches = invalidateSpy.mock.calls.filter(
      (c) => JSON.stringify((c[0] as { queryKey: unknown }).queryKey) === listKey
    );
    const unreadKey = JSON.stringify(notificationKeys.unreadCount());
    const afterReconnectUnreadRefetches = invalidateSpy.mock.calls.filter(
      (c) => JSON.stringify((c[0] as { queryKey: unknown }).queryKey) === unreadKey
    );
    expect(afterReconnectListRefetches.length).toBeGreaterThanOrEqual(1);
    expect(afterReconnectUnreadRefetches.length).toBeGreaterThanOrEqual(1);
  });
});
