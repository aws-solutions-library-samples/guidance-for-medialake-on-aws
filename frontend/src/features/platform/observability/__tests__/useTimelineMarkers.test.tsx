/**
 * useTimelineMarkers — alarms and deploys are separate requests, merged.
 *
 * Pinned: each kind is requested with its own `kind=` parameter, and alarm markers
 * are available while the (slow) deploy request is still pending — the latency fix
 * this split exists for.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

const pendingDeploy: { resolve?: (value: unknown) => void } = {};
const get = vi.fn((url: string) => {
  if (url.includes('kind=alarm')) {
    return Promise.resolve({
      data: {
        window: '24h',
        markers: [{ kind: 'alarm', at: '2026-10-03T12:00:00Z', label: 'a', detail: 'to ALARM' }],
        observedAt: 'x',
      },
    });
  }
  return new Promise((resolve) => {
    pendingDeploy.resolve = resolve;
  });
});

vi.mock('@/shared/api', () => ({ api: { get: (url: string) => get(url) } }));
vi.mock('@/utils/logger', () => ({ logger: { error: vi.fn(), warn: vi.fn(), info: vi.fn() } }));

import { useTimelineMarkers } from '../api';

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe('useTimelineMarkers', () => {
  it('requests alarms and deploys separately', async () => {
    renderHook(() => useTimelineMarkers('24h'), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    const urls = get.mock.calls.map(([url]) => url);
    expect(urls.some((url) => url.includes('kind=alarm'))).toBe(true);
    expect(urls.some((url) => url.includes('kind=deploy'))).toBe(true);
  });

  it('serves alarms before the deploy request finishes, then merges in time order', async () => {
    get.mockClear();
    const { result } = renderHook(() => useTimelineMarkers('24h'), { wrapper });
    await waitFor(() => expect(result.current.data?.markers).toHaveLength(1));
    expect(result.current.data?.markers[0].kind).toBe('alarm');
    expect(result.current.isLoading).toBe(true);

    pendingDeploy.resolve?.({
      data: {
        window: '24h',
        markers: [
          { kind: 'deploy', at: '2026-10-03T11:00:00Z', label: 'S', detail: 'UPDATE_COMPLETE' },
        ],
        observedAt: 'y',
      },
    });
    await waitFor(() => expect(result.current.data?.markers).toHaveLength(2));
    expect(result.current.data?.markers.map((m) => m.kind)).toEqual(['deploy', 'alarm']);
    expect(result.current.isLoading).toBe(false);
  });

  it('requests nothing while disabled', () => {
    get.mockClear();
    renderHook(() => useTimelineMarkers('24h', { enabled: false }), { wrapper });
    expect(get).not.toHaveBeenCalled();
  });
});
