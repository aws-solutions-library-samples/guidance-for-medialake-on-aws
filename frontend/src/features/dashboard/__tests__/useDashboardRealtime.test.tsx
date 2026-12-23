/**
 * useDashboardRealtime Hook Tests
 *
 * Verifies:
 * - Subscribe frame is sent on mount
 * - Unsubscribe frame is sent on unmount
 * - DashboardLayoutUpdated messages invalidate active + list queries
 * - Other message types are ignored
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

vi.mock('@/features/auth/store/authStore', () => ({
  useAuthUser: () => ({ id: 'user-123', tenantId: 'tenant-1' }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

describe('useDashboardRealtime', () => {
  let queryClient: QueryClient;
  let dispatchedEvents: CustomEvent[] = [];
  const originalDispatchEvent = window.dispatchEvent;

  function createWrapper() {
    return ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );
  }

  beforeEach(() => {
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    dispatchedEvents = [];
    (window as { __realtimeWsConnected?: boolean }).__realtimeWsConnected = false;

    window.dispatchEvent = vi.fn((event: Event) => {
      if (event instanceof CustomEvent && event.type === 'realtime-ws-send') {
        dispatchedEvents.push(event);
      }
      return originalDispatchEvent.call(window, event);
    });
  });

  afterEach(() => {
    window.dispatchEvent = originalDispatchEvent;
    queryClient.clear();
  });

  it('sends subscribe frame on mount', async () => {
    const { useDashboardRealtime } = await import('../hooks/useDashboardRealtime');

    renderHook(() => useDashboardRealtime(), { wrapper: createWrapper() });

    const subscribeEvents = dispatchedEvents.filter((e) => e.detail?.type === 'subscribe');
    expect(subscribeEvents.length).toBeGreaterThanOrEqual(1);
    expect(subscribeEvents[0].detail.channel).toBe('dashboard:user:user-123');
  });

  it('sends unsubscribe frame on unmount', async () => {
    const { useDashboardRealtime } = await import('../hooks/useDashboardRealtime');

    const { unmount } = renderHook(() => useDashboardRealtime(), {
      wrapper: createWrapper(),
    });

    dispatchedEvents = [];
    vi.useFakeTimers();
    try {
      unmount();
      // The shared channel hook releases the server-side subscription after a
      // short grace period, so a quick remount does not drop and re-add it.
      vi.advanceTimersByTime(5_000);
    } finally {
      vi.useRealTimers();
    }

    const unsubscribeEvents = dispatchedEvents.filter((e) => e.detail?.type === 'unsubscribe');
    expect(unsubscribeEvents).toHaveLength(1);
    expect(unsubscribeEvents[0].detail.channel).toBe('dashboard:user:user-123');
  });

  it('polls while the socket never connects (a private deployment)', async () => {
    const { useDashboardRealtime } = await import('../hooks/useDashboardRealtime');
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');

    vi.useFakeTimers();
    try {
      renderHook(() => useDashboardRealtime(), { wrapper: createWrapper() });
      expect(invalidate).not.toHaveBeenCalled();
      vi.advanceTimersByTime(60_000);
    } finally {
      vi.useRealTimers();
    }

    // Two queries (active dashboard, lists) on each of two 30 s ticks.
    expect(invalidate).toHaveBeenCalledTimes(4);
  });

  it('invalidates queries on DashboardLayoutUpdated message', async () => {
    const { useDashboardRealtime } = await import('../hooks/useDashboardRealtime');
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    renderHook(() => useDashboardRealtime(), { wrapper: createWrapper() });

    window.dispatchEvent(
      new CustomEvent('theme-ws-message', {
        detail: { type: 'DashboardLayoutUpdated', dashboard_id: 'dash-1', action: 'save' },
      })
    );

    expect(invalidateSpy).toHaveBeenCalledWith(
      expect.objectContaining({ queryKey: ['dashboards', 'active'] })
    );
    expect(invalidateSpy).toHaveBeenCalledWith(
      expect.objectContaining({ queryKey: ['dashboards', 'list'] })
    );
  });

  it('ignores messages with other types', async () => {
    const { useDashboardRealtime } = await import('../hooks/useDashboardRealtime');
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    renderHook(() => useDashboardRealtime(), { wrapper: createWrapper() });

    invalidateSpy.mockClear();

    window.dispatchEvent(
      new CustomEvent('theme-ws-message', {
        detail: { type: 'execution.status', execution_id: 'ex-1' },
      })
    );

    expect(invalidateSpy).not.toHaveBeenCalled();
  });

  it('resubscribes on realtime-ws-open', async () => {
    const { useDashboardRealtime } = await import('../hooks/useDashboardRealtime');

    renderHook(() => useDashboardRealtime(), { wrapper: createWrapper() });

    dispatchedEvents = [];
    window.dispatchEvent(new CustomEvent('realtime-ws-open'));

    const subscribeEvents = dispatchedEvents.filter((e) => e.detail?.type === 'subscribe');
    expect(subscribeEvents).toHaveLength(1);
    expect(subscribeEvents[0].detail.channel).toBe('dashboard:user:user-123');
  });
});
