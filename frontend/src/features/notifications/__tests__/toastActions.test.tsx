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

describe('live toast actions', () => {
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

  it('a "Download ready" toast carries the Download action from the snake_case envelope', async () => {
    // Found on a test deployment: the realtime envelope is snake_case (action_url), the toast read
    // only actionUrl, so the toast had no action at all.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderHook(
      () =>
        useWebSocketNotifications({
          isAuthenticated: true,
          getAccessToken,
          wsEndpoint: 'wss://example.test/dev',
          userId: 'u-1',
        }),
      { wrapper: makeWrapper(qc) }
    );
    await act(async () => {
      await Promise.resolve();
    });
    const socket = MockWebSocket.instances[0];
    await act(async () => {
      socket.simulateOpen();
    });
    const navigated: string[] = [];
    const onNav = (e: Event) => navigated.push((e as CustomEvent<{ url: string }>).detail.url);
    window.addEventListener('notification-navigate', onNav);
    await act(async () => {
      socket.simulateMessage({
        type: 'notification',
        channels: ['notification_center', 'realtime', 'toast'],
        notification: {
          notification_id: 'n1',
          type: 'job_completed',
          title: 'Download ready',
          body: 'ready',
          action_url: '/?activity=j1',
          actions: [
            { id: 'download', label: 'Download', kind: 'navigate', url: '/?download=j1' },
            {
              id: 'view-download',
              label: 'View in Activity',
              kind: 'navigate',
              url: '/?activity=j1',
            },
          ],
        },
      });
    });
    expect(toastMock.info).toHaveBeenCalledTimes(1);
    const [, options] = toastMock.info.mock.calls[0];
    expect(options.action.label).toBe('Download');
    options.action.onClick();
    expect(navigated).toEqual(['/?download=j1']);
    window.removeEventListener('notification-navigate', onNav);
  });
});
