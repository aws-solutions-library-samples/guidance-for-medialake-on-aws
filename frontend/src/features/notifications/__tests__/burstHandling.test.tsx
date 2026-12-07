/**
 * A high-velocity burst over the realtime socket must not flood the user or the
 * network: toasts fold into one summary and the notification queries refetch on
 * a throttle instead of once per message.
 */
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import React from 'react';

const toastMock = vi.hoisted(() => ({ info: vi.fn(), error: vi.fn(), dismiss: vi.fn() }));
vi.mock('@/shared/toast', () => ({ toast: toastMock }));

import {
  INVALIDATE_THROTTLE_MS,
  useWebSocketNotifications,
} from '../hooks/useWebSocketNotifications';
import { notificationKeys } from '../api/keys';
import { SUMMARY_TOAST_ID } from '../utils/notificationToasts';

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

describe('realtime notification bursts', () => {
  let originalWebSocket: typeof WebSocket;

  beforeEach(() => {
    MockWebSocket.instances = [];
    vi.clearAllMocks();
    originalWebSocket = globalThis.WebSocket;
    // @ts-expect-error test double
    globalThis.WebSocket = MockWebSocket;
  });

  afterEach(() => {
    globalThis.WebSocket = originalWebSocket;
    vi.useRealTimers();
  });

  it('folds 200 messages into one summary toast and throttles refetches', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(qc, 'invalidateQueries');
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
    vi.useFakeTimers();

    await act(async () => {
      for (let i = 0; i < 200; i++) {
        socket.simulateMessage({
          type: 'notification',
          channels: ['notification_center', 'realtime', 'toast'],
          notification: {
            notification_id: `n${i}`,
            type: 'job_completed',
            title: `Job ${i}`,
            body: 'done',
          },
        });
      }
    });

    const toastIds = toastMock.info.mock.calls.map(([, o]) => (o as { id?: string }).id);
    // Three individual toasts, then the summary.
    expect(toastIds.filter((id) => id !== SUMMARY_TOAST_ID)).toHaveLength(3);
    expect(toastIds.filter((id) => id === SUMMARY_TOAST_ID)).toHaveLength(1);

    const listCalls = () =>
      invalidate.mock.calls.filter(
        ([f]) => JSON.stringify(f?.queryKey) === JSON.stringify(notificationKeys.lists())
      );
    // One immediate refetch for the whole burst; the rest wait for the trailing one.
    expect(listCalls()).toHaveLength(1);
    expect(listCalls()[0][1]).toEqual({ cancelRefetch: false });
    await act(async () => {
      vi.advanceTimersByTime(INVALIDATE_THROTTLE_MS);
    });
    expect(listCalls()).toHaveLength(2);
    await act(async () => {
      vi.advanceTimersByTime(INVALIDATE_THROTTLE_MS * 5);
    });
    expect(listCalls()).toHaveLength(2);
  });
});
