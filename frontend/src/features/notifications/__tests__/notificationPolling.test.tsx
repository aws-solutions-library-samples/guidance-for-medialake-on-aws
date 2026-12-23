/**
 * Notifications without a socket.
 *
 * A private deployment has no WebSocket endpoint the browser can reach. The
 * socket is what showed the toast, refreshed the bell and told the chat panel
 * and the downloads tray that a job finished, so in that mode none of it
 * happened. The polling fallback reads unread notifications instead and treats
 * each new one as if it had arrived on the socket.
 */

import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { Notification } from '../types';

const list = vi.fn();
const present = vi.fn();
const dispose = vi.fn();

vi.mock('../api/client', () => ({
  notificationApi: { list: (...args: unknown[]) => list(...args) },
}));
vi.mock('../utils/notificationToasts', () => ({
  createNotificationToastPresenter: () => ({ present, dispose }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import {
  NOTIFICATION_POLL_MS,
  NOTIFICATION_POLL_START_DELAY_MS,
  takeUnseen,
  useNotificationPolling,
} from '../hooks/useNotificationPolling';
import { notificationKeys } from '../api/keys';

function notification(id: string, type: Notification['type'], createdAt: string): Notification {
  return {
    notificationId: id,
    type,
    title: id,
    body: '',
    read: false,
    priority: 'normal',
    createdAt,
  } as Notification;
}

function page(items: Notification[]) {
  return Promise.resolve({ data: { items } });
}

async function flush(ms: number): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

describe('takeUnseen', () => {
  it('reports nothing on the baseline read and remembers what it saw', () => {
    const seen = new Set<string>();
    const first = [notification('a', 'job_completed', '2026-01-01T00:00:00Z')];
    expect(takeUnseen(first, seen, true)).toEqual([]);
    expect(takeUnseen(first, seen, false)).toEqual([]);
  });

  it('returns only the new ones, oldest first', () => {
    const seen = new Set<string>(['a']);
    const unread = [
      notification('c', 'job_failed', '2026-01-01T00:02:00Z'),
      notification('b', 'job_completed', '2026-01-01T00:01:00Z'),
      notification('a', 'job_completed', '2026-01-01T00:00:00Z'),
    ];
    expect(takeUnseen(unread, seen, false).map((n) => n.notificationId)).toEqual(['b', 'c']);
  });
});

describe('useNotificationPolling', () => {
  let queryClient: QueryClient;
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );

  beforeEach(() => {
    vi.useFakeTimers();
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    list.mockReset();
    present.mockReset();
    dispose.mockReset();
    Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
  });

  afterEach(() => {
    vi.useRealTimers();
    queryClient.clear();
  });

  it('asks for nothing while the socket is connected', async () => {
    renderHook(() => useNotificationPolling({ enabled: false }), { wrapper });
    await flush(NOTIFICATION_POLL_START_DELAY_MS + NOTIFICATION_POLL_MS * 2);
    expect(list).not.toHaveBeenCalled();
  });

  it('asks for nothing when the socket connects inside the start delay', async () => {
    const { rerender } = renderHook(({ enabled }) => useNotificationPolling({ enabled }), {
      wrapper,
      initialProps: { enabled: true },
    });
    await flush(NOTIFICATION_POLL_START_DELAY_MS - 1);
    rerender({ enabled: false });
    await flush(NOTIFICATION_POLL_MS * 2);
    expect(list).not.toHaveBeenCalled();
  });

  it('does not toast what was already unread when polling began', async () => {
    list.mockReturnValue(page([notification('old', 'job_completed', '2026-01-01T00:00:00Z')]));
    renderHook(() => useNotificationPolling({ enabled: true }), { wrapper });
    await flush(NOTIFICATION_POLL_START_DELAY_MS);
    expect(list).toHaveBeenCalledWith(expect.objectContaining({ read: false }));
    expect(present).not.toHaveBeenCalled();
  });

  it('toasts a new notification, refreshes the bell and announces a finished job', async () => {
    const old = notification('old', 'job_completed', '2026-01-01T00:00:00Z');
    const fresh = notification('new', 'job_completed', '2026-01-01T00:05:00Z');
    list.mockReturnValueOnce(page([old])).mockReturnValue(page([fresh, old]));
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    const announced: unknown[] = [];
    const onJob = (e: Event) => announced.push((e as CustomEvent).detail);
    window.addEventListener('workflow-notification', onJob);

    renderHook(() => useNotificationPolling({ enabled: true }), { wrapper });
    await flush(NOTIFICATION_POLL_START_DELAY_MS);
    await flush(NOTIFICATION_POLL_MS);
    window.removeEventListener('workflow-notification', onJob);

    expect(present).toHaveBeenCalledTimes(1);
    expect(present).toHaveBeenCalledWith(fresh);
    expect(announced).toEqual([fresh]);
    const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey);
    expect(keys).toContainEqual(notificationKeys.lists());
    expect(keys).toContainEqual(notificationKeys.unreadCount());
    expect(keys).toContainEqual(notificationKeys.summary());

    // The same notification is not news twice.
    await flush(NOTIFICATION_POLL_MS);
    expect(present).toHaveBeenCalledTimes(1);
  });

  it('honours the toast switch but still refreshes the bell', async () => {
    const fresh = notification('new', 'job_completed', '2026-01-01T00:05:00Z');
    list.mockReturnValueOnce(page([])).mockReturnValue(page([fresh]));
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');

    renderHook(
      () => useNotificationPolling({ enabled: true, toastPreferences: { toastEnabled: false } }),
      { wrapper }
    );
    await flush(NOTIFICATION_POLL_START_DELAY_MS);
    await flush(NOTIFICATION_POLL_MS);

    expect(present).not.toHaveBeenCalled();
    expect(invalidate).toHaveBeenCalled();
  });

  it('keeps polling after a failed read', async () => {
    const fresh = notification('new', 'job_failed', '2026-01-01T00:05:00Z');
    list
      .mockReturnValueOnce(page([]))
      // Made when called: a rejection created up front is "unhandled" until then.
      .mockImplementationOnce(() => Promise.reject(new Error('503')))
      .mockReturnValue(page([fresh]));

    renderHook(() => useNotificationPolling({ enabled: true }), { wrapper });
    await flush(NOTIFICATION_POLL_START_DELAY_MS);
    await flush(NOTIFICATION_POLL_MS);
    expect(present).not.toHaveBeenCalled();
    await flush(NOTIFICATION_POLL_MS);
    expect(present).toHaveBeenCalledWith(fresh);
  });

  it('stops when the socket connects', async () => {
    list.mockReturnValue(page([]));
    const { rerender } = renderHook(({ enabled }) => useNotificationPolling({ enabled }), {
      wrapper,
      initialProps: { enabled: true },
    });
    await flush(NOTIFICATION_POLL_START_DELAY_MS);
    const calls = list.mock.calls.length;
    rerender({ enabled: false });
    await flush(NOTIFICATION_POLL_MS * 3);
    expect(list.mock.calls.length).toBe(calls);
    expect(dispose).toHaveBeenCalled();
  });
});
