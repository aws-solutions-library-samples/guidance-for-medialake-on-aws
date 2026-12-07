/**
 * Socket identity vs. display preferences.
 *
 * The app shell passes `toastPreferences` from a query that resolves AFTER
 * sign-in (and changes whenever the user edits their preferences). Those
 * preferences only decide how an incoming legacy message is displayed — they
 * must never tear down and re-open the shared WebSocket.
 *
 * Regression: `toastPreferences` was a dependency of handleMessage → connect →
 * the connect/disconnect effect, so the socket was closed and re-opened (fresh
 * handshake, channel re-subscribe, `realtime-ws-close/open` churn for every
 * realtime consumer) each time the preferences settled or changed.
 */
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';

const toastMock = vi.hoisted(() => ({ info: vi.fn(), error: vi.fn() }));
vi.mock('@/shared/toast', () => ({ toast: toastMock }));

import { useWebSocketNotifications } from '../hooks/useWebSocketNotifications';
import type { ToastPreferences } from '../utils/channelRouter';

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  static OPEN = 1;
  readyState = 0;
  closed = false;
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
    this.closed = true;
    this.readyState = 3;
  }

  simulateOpen() {
    this.readyState = MockWebSocket.OPEN;
    this.onopen?.();
  }

  simulateMessage(message: unknown) {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
}

function makeWrapper(qc: QueryClient) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  };
}

const getAccessToken = async () => 'token-abc';

function legacyNotification(id: string) {
  // A legacy push carries `payload` and no server-selected `channels`, so the
  // client routes it with the CURRENT toast preferences.
  return {
    type: 'notification',
    payload: {
      notificationId: id,
      type: 'job_completed',
      title: `Job ${id} done`,
      body: 'ok',
    },
  };
}

describe('useWebSocketNotifications — toast preferences do not reconnect the socket', () => {
  let originalWebSocket: typeof WebSocket;

  beforeEach(() => {
    MockWebSocket.instances = [];
    toastMock.info.mockClear();
    toastMock.error.mockClear();
    originalWebSocket = globalThis.WebSocket;
    // @ts-expect-error test double
    globalThis.WebSocket = MockWebSocket;
  });

  afterEach(() => {
    globalThis.WebSocket = originalWebSocket;
  });

  it('keeps one socket open while preferences load and change, and routes with the latest preferences', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });

    const { rerender, unmount } = renderHook(
      ({ prefs }: { prefs?: ToastPreferences }) =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken,
          wsEndpoint: 'wss://example.test/dev',
          userId: 'u-1',
          toastPreferences: prefs,
        }),
      {
        wrapper: makeWrapper(qc),
        initialProps: { prefs: undefined as ToastPreferences | undefined },
      }
    );

    await act(async () => {
      await Promise.resolve();
    });
    expect(MockWebSocket.instances).toHaveLength(1);
    const socket = MockWebSocket.instances[0];
    await act(async () => {
      socket.simulateOpen();
    });

    // Preferences query resolves after sign-in…
    rerender({ prefs: { toastEnabled: true, toastDisabledTypes: [] } });
    await act(async () => {
      await Promise.resolve();
    });
    // …then the user turns toasts off.
    rerender({ prefs: { toastEnabled: false, toastDisabledTypes: [] } });
    await act(async () => {
      await Promise.resolve();
    });

    expect(MockWebSocket.instances).toHaveLength(1);
    expect(socket.closed).toBe(false);

    // The still-open socket honours the latest preferences (no stale closure).
    await act(async () => {
      socket.simulateMessage(legacyNotification('n-1'));
    });
    expect(toastMock.info).not.toHaveBeenCalled();

    rerender({ prefs: { toastEnabled: true, toastDisabledTypes: [] } });
    await act(async () => {
      socket.simulateMessage(legacyNotification('n-2'));
    });
    expect(toastMock.info).toHaveBeenCalledTimes(1);
    expect(MockWebSocket.instances).toHaveLength(1);

    unmount();
    expect(socket.closed).toBe(true);
  });
});
