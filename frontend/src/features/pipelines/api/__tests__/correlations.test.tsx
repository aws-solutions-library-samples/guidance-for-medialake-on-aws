/**
 * Correlation API — realtime wiring and query keys (E-5).
 *
 * Pins the channel the live hook subscribes to, that a burst of frames becomes
 * ONE reconciling refetch of both the graph and the cost, that reconnect
 * reconciles from REST, and that the keys sit outside `executionKeys.lists()` so
 * the tenant-wide executions socket does not sweep a graph read on every status
 * change.
 */

import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { executionKeys } from '../executions';
import { correlationKeys, useCorrelationLive } from '../correlations';

function makeWrapper(qc: QueryClient) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  };
}

describe('correlationKeys', () => {
  it('lives under the executions namespace but outside lists()', () => {
    const graph = correlationKeys.graph('corr-1');
    expect(graph.slice(0, executionKeys.all.length)).toEqual([...executionKeys.all]);
    const lists = executionKeys.lists();
    expect(graph.slice(0, lists.length)).not.toEqual([...lists]);
  });

  it('distinguishes graph, cost and by-asset', () => {
    const keys = [
      correlationKeys.graph('c'),
      correlationKeys.cost('c'),
      correlationKeys.byAsset('c'),
    ].map((k) => JSON.stringify(k));
    expect(new Set(keys).size).toBe(3);
  });
});

describe('useCorrelationLive', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  it('subscribes to the correlation channel', () => {
    const sent: unknown[] = [];
    const onSend = (e: Event) => sent.push((e as CustomEvent).detail);
    window.addEventListener('realtime-ws-send', onSend);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderHook(() => useCorrelationLive('corr-1'), { wrapper: makeWrapper(qc) });

    window.removeEventListener('realtime-ws-send', onSend);
    expect(sent).toContainEqual({ type: 'subscribe', channel: 'executions:correlation:corr-1' });
    vi.useRealTimers();
  });

  it('stays idle without a correlation id', () => {
    const sent: unknown[] = [];
    const onSend = (e: Event) => sent.push((e as CustomEvent).detail);
    window.addEventListener('realtime-ws-send', onSend);

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderHook(() => useCorrelationLive(null), { wrapper: makeWrapper(qc) });

    window.removeEventListener('realtime-ws-send', onSend);
    expect(sent).toEqual([]);
    vi.useRealTimers();
  });

  it('coalesces a burst of frames into one refetch of graph AND cost', () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(qc, 'invalidateQueries');
    renderHook(() => useCorrelationLive('corr-1'), { wrapper: makeWrapper(qc) });

    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-open'));
    });
    // Open reconciles once (graph + cost). Clear so the burst is measured alone.
    invalidate.mockClear();

    act(() => {
      for (let i = 0; i < 5; i += 1) {
        window.dispatchEvent(
          new CustomEvent('theme-ws-message', {
            detail: { type: 'execution.status', execution_id: `e${i}`, correlation_id: 'corr-1' },
          })
        );
      }
    });
    expect(invalidate).not.toHaveBeenCalled();

    act(() => {
      vi.advanceTimersByTime(500);
    });
    const keys = invalidate.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey));
    expect(keys).toEqual([
      JSON.stringify(correlationKeys.graph('corr-1')),
      JSON.stringify(correlationKeys.cost('corr-1')),
    ]);
    vi.useRealTimers();
  });

  it('reconciles from REST on (re)connect', () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(qc, 'invalidateQueries');
    const { result } = renderHook(() => useCorrelationLive('corr-1'), {
      wrapper: makeWrapper(qc),
    });

    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-open'));
    });
    expect(result.current.isLive).toBe(true);
    expect(invalidate.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey))).toEqual([
      JSON.stringify(correlationKeys.graph('corr-1')),
      JSON.stringify(correlationKeys.cost('corr-1')),
    ]);

    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-close'));
    });
    expect(result.current.isLive).toBe(false);
    expect(result.current.showPausedIndicator).toBe(true);
    vi.useRealTimers();
  });

  it('ignores frames of other types', () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(qc, 'invalidateQueries');
    renderHook(() => useCorrelationLive('corr-1'), { wrapper: makeWrapper(qc) });
    act(() => {
      window.dispatchEvent(new CustomEvent('realtime-ws-open'));
    });
    invalidate.mockClear();
    act(() => {
      window.dispatchEvent(
        new CustomEvent('theme-ws-message', { detail: { type: 'ThemeUpdated' } })
      );
      vi.advanceTimersByTime(1000);
    });
    expect(invalidate).not.toHaveBeenCalled();
    vi.useRealTimers();
  });
});
