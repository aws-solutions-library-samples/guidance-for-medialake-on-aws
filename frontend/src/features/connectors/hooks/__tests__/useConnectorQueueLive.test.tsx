/**
 * useConnectorQueueLive — realtime gauge wiring tests.
 *
 * Verifies the hook subscribes the tenant connectors channel over the shared
 * WS send-bridge, patches queue/DLQ gauges into the list + detail caches on a
 * `connector.queue_stats` frame, and degrades to paused on socket close.
 */

import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, it, expect, vi, beforeEach } from 'vitest';

const { mockUseAuthUser } = vi.hoisted(() => ({ mockUseAuthUser: vi.fn() }));
vi.mock('@/features/auth', () => ({ useAuthUser: () => mockUseAuthUser() }));

import { useConnectorQueueLive } from '../useConnectorQueueLive';
import { connectorKeys } from '../../api';
import type { Connector } from '../../types';

function makeConnector(over: Partial<Connector> = {}): Connector {
  return {
    connectorId: 'c-1',
    name: 'bucket one',
    connectorType: 's3',
    status: 'active',
    config: { bucketName: 'b1', bucketRegion: 'us-east-1' },
    capabilities: ['browse', 'sync', 'upload'],
    ownership: 'customer',
    objectCount: 100,
    totalSize: 0,
    createdAt: '2026-07-01T00:00:00Z',
    updatedAt: '2026-07-01T00:00:00Z',
    ...over,
  } as Connector;
}

describe('useConnectorQueueLive', () => {
  let qc: QueryClient;

  function wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  }

  beforeEach(() => {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    mockUseAuthUser.mockReturnValue({ tenantId: 't-1' });
    vi.restoreAllMocks();
  });

  it('subscribes the tenant connectors channel on mount', () => {
    const sent: unknown[] = [];
    const onSend = (e: Event) => sent.push((e as CustomEvent).detail);
    window.addEventListener('realtime-ws-send', onSend);

    renderHook(() => useConnectorQueueLive(), { wrapper });

    window.removeEventListener('realtime-ws-send', onSend);
    expect(sent).toContainEqual({ type: 'subscribe', channel: 'connectors:tenant:t-1' });
  });

  it('stays idle without a tenant id', () => {
    mockUseAuthUser.mockReturnValue(undefined);
    const sent: unknown[] = [];
    const onSend = (e: Event) => sent.push((e as CustomEvent).detail);
    window.addEventListener('realtime-ws-send', onSend);

    renderHook(() => useConnectorQueueLive(), { wrapper });

    window.removeEventListener('realtime-ws-send', onSend);
    expect(sent).toHaveLength(0);
  });

  it('patches queue stats into every list variant and the detail cache', () => {
    const listKeyA = connectorKeys.list(undefined as never);
    const listKeyB = connectorKeys.list({ status: 'active' } as never);
    qc.setQueryData(listKeyA, [makeConnector(), makeConnector({ connectorId: 'c-2' })]);
    qc.setQueryData(listKeyB, [makeConnector()]);
    qc.setQueryData(connectorKeys.detail('c-1'), makeConnector());

    renderHook(() => useConnectorQueueLive(), { wrapper });

    act(() => {
      window.dispatchEvent(
        new CustomEvent('theme-ws-message', {
          detail: {
            type: 'connector.queue_stats',
            connectorId: 'c-1',
            queueDepth: 7,
            sqsDlqDepth: 1,
            lambdaDlqDepth: 2,
            humanReviewPending: 3,
            sampledAt: '2026-07-20T12:00:00Z',
          },
        })
      );
    });

    const listA = qc.getQueryData<Connector[]>(listKeyA);
    expect(listA?.[0].queueStats?.queueDepth).toBe(7);
    expect(listA?.[0].bufferedEventCount).toBe(7); // kept in sync (BUFFERED badge)
    expect(listA?.[1].queueStats).toBeUndefined(); // other connectors untouched

    const listB = qc.getQueryData<Connector[]>(listKeyB);
    expect(listB?.[0].queueStats?.sqsDlqDepth).toBe(1);

    const detail = qc.getQueryData<Connector>(connectorKeys.detail('c-1'));
    expect(detail?.queueStats?.humanReviewPending).toBe(3);
  });

  it('ignores frames without a connectorId and non-queue-stats types', () => {
    const listKey = connectorKeys.list(undefined as never);
    qc.setQueryData(listKey, [makeConnector()]);

    renderHook(() => useConnectorQueueLive(), { wrapper });

    act(() => {
      window.dispatchEvent(
        new CustomEvent('theme-ws-message', {
          detail: { type: 'connector.queue_stats', queueDepth: 9 }, // no connectorId
        })
      );
      window.dispatchEvent(
        new CustomEvent('theme-ws-message', {
          detail: { type: 'execution.status', connectorId: 'c-1', queueDepth: 9 },
        })
      );
    });

    expect(qc.getQueryData<Connector[]>(listKey)?.[0].queueStats).toBeUndefined();
  });

  it('goes live on open and paused on close', () => {
    const { result } = renderHook(() => useConnectorQueueLive(), { wrapper });
    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-open'));
    });
    expect(result.current.isLive).toBe(true);

    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-close'));
    });
    expect(result.current.isLive).toBe(false);
    expect(result.current.showPausedIndicator).toBe(true);
  });

  it('invalidates list AND detail caches on reconnect', () => {
    const invalidate = vi.spyOn(qc, 'invalidateQueries');
    renderHook(() => useConnectorQueueLive(), { wrapper });

    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-open'));
    });

    // Frames missed while offline carry no deltas — an open detail page must
    // resync on reconnect too, not just the grid.
    expect(invalidate).toHaveBeenCalledWith({ queryKey: connectorKeys.lists() });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: connectorKeys.details() });
  });

  it('polls (invalidates) on an interval while the socket is not delivering', () => {
    vi.useFakeTimers();
    try {
      const invalidate = vi.spyOn(qc, 'invalidateQueries');
      renderHook(() => useConnectorQueueLive(), { wrapper });

      // Never went live (no realtime-ws-open) → degrade path owns freshness.
      act(() => {
        vi.advanceTimersByTime(30_000);
      });
      expect(invalidate).toHaveBeenCalledWith({ queryKey: connectorKeys.lists() });
      expect(invalidate).toHaveBeenCalledWith({ queryKey: connectorKeys.details() });

      // Going live stops the fallback poll.
      act(() => {
        window.dispatchEvent(new CustomEvent('realtime-ws-open'));
      });
      invalidate.mockClear();
      act(() => {
        vi.advanceTimersByTime(90_000);
      });
      expect(invalidate).not.toHaveBeenCalled();

      // Socket loss resumes it.
      act(() => {
        window.dispatchEvent(new CustomEvent('realtime-ws-close'));
      });
      invalidate.mockClear();
      act(() => {
        vi.advanceTimersByTime(30_000);
      });
      expect(invalidate).toHaveBeenCalledWith({ queryKey: connectorKeys.lists() });
    } finally {
      vi.useRealTimers();
    }
  });

  describe('connector.provisioning frames', () => {
    const frame = (over: Record<string, unknown> = {}) =>
      new CustomEvent('theme-ws-message', {
        detail: {
          type: 'connector.provisioning',
          connectorId: 'c-1',
          status: 'provisioning',
          state: 'running',
          step: 3,
          totalSteps: 9,
          stepKey: 'ingestion_queue',
          updatedAt: '2026-07-20T12:00:00Z',
          ...over,
        },
      });

    it('patches the step into every list variant and the detail cache', () => {
      const base = makeConnector({ status: 'provisioning' });
      const listKeyA = connectorKeys.list(undefined as never);
      const listKeyB = connectorKeys.list({ status: 'provisioning' } as never);
      qc.setQueryData(listKeyA, [base, makeConnector({ connectorId: 'c-2' })]);
      qc.setQueryData(listKeyB, [base]);
      qc.setQueryData(connectorKeys.detail('c-1'), base);
      renderHook(() => useConnectorQueueLive(), { wrapper });

      act(() => {
        window.dispatchEvent(frame());
      });

      const a = qc.getQueryData<Connector[]>(listKeyA);
      expect(a?.[0].provisioning).toMatchObject({
        state: 'running',
        step: 3,
        totalSteps: 9,
        stepKey: 'ingestion_queue',
      });
      expect(a?.[1].provisioning).toBeUndefined(); // other connectors untouched
      expect(qc.getQueryData<Connector[]>(listKeyB)?.[0].provisioning?.step).toBe(3);
      expect(qc.getQueryData<Connector>(connectorKeys.detail('c-1'))?.provisioning?.step).toBe(3);
    });

    it('does not refetch while the run goes on, and does when it ends', () => {
      qc.setQueryData(connectorKeys.detail('c-1'), makeConnector({ status: 'provisioning' }));
      const invalidate = vi.spyOn(qc, 'invalidateQueries');
      renderHook(() => useConnectorQueueLive(), { wrapper });
      act(() => {
        window.dispatchEvent(new CustomEvent('realtime-ws-open'));
      });
      invalidate.mockClear();

      act(() => {
        window.dispatchEvent(frame());
      });
      expect(invalidate).not.toHaveBeenCalled();

      act(() => {
        window.dispatchEvent(frame({ status: 'active', state: 'succeeded', step: 9 }));
      });
      const detail = qc.getQueryData<Connector>(connectorKeys.detail('c-1'));
      expect(detail?.status).toBe('active');
      expect(invalidate).toHaveBeenCalledWith({ queryKey: connectorKeys.detail('c-1') });
      expect(invalidate).toHaveBeenCalledWith({ queryKey: connectorKeys.lists() });
    });

    it('carries the error of a failed run', () => {
      qc.setQueryData(connectorKeys.detail('c-1'), makeConnector({ status: 'provisioning' }));
      renderHook(() => useConnectorQueueLive(), { wrapper });

      act(() => {
        window.dispatchEvent(
          frame({
            status: 'error',
            state: 'failed',
            error: { code: 'ROLE_FAILED', message: 'The role could not be created' },
          })
        );
      });

      const detail = qc.getQueryData<Connector>(connectorKeys.detail('c-1'));
      expect(detail?.status).toBe('error');
      expect(detail?.provisioning?.error).toEqual({
        code: 'ROLE_FAILED',
        message: 'The role could not be created',
      });
    });

    it('still applies queue stats frames beside provisioning ones', () => {
      qc.setQueryData(connectorKeys.detail('c-1'), makeConnector());
      renderHook(() => useConnectorQueueLive(), { wrapper });
      act(() => {
        window.dispatchEvent(
          new CustomEvent('theme-ws-message', {
            detail: { type: 'connector.queue_stats', connectorId: 'c-1', queueDepth: 4 },
          })
        );
      });
      expect(qc.getQueryData<Connector>(connectorKeys.detail('c-1'))?.queueStats?.queueDepth).toBe(
        4
      );
    });
  });
});
