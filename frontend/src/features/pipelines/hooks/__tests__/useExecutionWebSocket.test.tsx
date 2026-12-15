/**
 * useExecutionWebSocket — invalidation coalescing.
 *
 * A bucket sync of thousands of objects sends thousands of step frames a minute.
 * Each one used to refetch every loaded page of every execution list, which on a
 * test deployment sent the list query ~33 times a second and tripped the WAF's
 * per-IP rate limit, locking the user out of the site. These tests pin that a
 * burst of frames costs one refresh per window, that a quiet spell refreshes at
 * once, and that a resubscribe is never held back.
 */

import { renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { invalidateMock, channelMock } = vi.hoisted(() => ({
  invalidateMock: vi.fn(),
  channelMock: vi.fn(),
}));

vi.mock('@tanstack/react-query', () => ({
  useQueryClient: () => ({ invalidateQueries: invalidateMock }),
}));
vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ tenantId: 't1' }) }));
vi.mock('@/shared/realtime', () => ({
  useRealtimeChannel: (...args: unknown[]) => {
    channelMock(...args);
    return { isLive: true, status: 'live', refetching: false, showPausedIndicator: false };
  },
}));

import { INVALIDATE_WINDOW_MS, useExecutionWebSocket } from '../useExecutionWebSocket';

type Handlers = { onMessage: () => void; onResubscribe: () => void };
const handlers = () => channelMock.mock.calls[channelMock.mock.calls.length - 1][1] as Handlers;
/** Each refresh invalidates two keys (lists and details). */
const refreshes = () => invalidateMock.mock.calls.length / 2;

describe('useExecutionWebSocket — coalescing', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-11T00:00:00Z'));
    invalidateMock.mockReset();
    channelMock.mockReset();
  });
  afterEach(() => vi.useRealTimers());

  it('refreshes at once for the first frame after a quiet spell', () => {
    renderHook(() => useExecutionWebSocket());
    handlers().onMessage();
    expect(refreshes()).toBe(1);
  });

  it('folds a burst of 500 frames into the first refresh and one at the end of the window', () => {
    renderHook(() => useExecutionWebSocket());
    for (let i = 0; i < 500; i += 1) handlers().onMessage();
    expect(refreshes()).toBe(1);

    vi.advanceTimersByTime(INVALIDATE_WINDOW_MS);
    expect(refreshes()).toBe(2);

    // Nothing else is owed once the burst has been folded in.
    vi.advanceTimersByTime(INVALIDATE_WINDOW_MS * 5);
    expect(refreshes()).toBe(2);
  });

  it('keeps a steady stream to one refresh per window', () => {
    renderHook(() => useExecutionWebSocket());
    // 30 seconds of a frame every 50 ms: 600 frames.
    for (let i = 0; i < 600; i += 1) {
      handlers().onMessage();
      vi.advanceTimersByTime(50);
    }
    vi.advanceTimersByTime(INVALIDATE_WINDOW_MS);
    // About one per window, never one per frame.
    expect(refreshes()).toBeLessThanOrEqual(30_000 / INVALIDATE_WINDOW_MS + 2);
    expect(refreshes()).toBeGreaterThanOrEqual(30_000 / INVALIDATE_WINDOW_MS - 1);
  });

  it('reuses a refetch in flight instead of cancelling and restarting it', () => {
    renderHook(() => useExecutionWebSocket());
    handlers().onMessage();
    for (const call of invalidateMock.mock.calls) {
      expect(call[1]).toEqual({ cancelRefetch: false });
    }
  });

  it('never holds back a resubscribe, which may have missed frames', () => {
    renderHook(() => useExecutionWebSocket());
    handlers().onMessage();
    handlers().onResubscribe();
    expect(refreshes()).toBe(2);
  });

  it('drops a scheduled refresh when the page goes away', () => {
    const { unmount } = renderHook(() => useExecutionWebSocket());
    handlers().onMessage();
    handlers().onMessage(); // scheduled for the end of the window
    unmount();
    vi.advanceTimersByTime(INVALIDATE_WINDOW_MS);
    expect(refreshes()).toBe(1);
  });
});
