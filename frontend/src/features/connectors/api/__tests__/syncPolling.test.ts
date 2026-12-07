/**
 * Connector sync — live refresh while a sync runs.
 *
 * A manual sync's history row stayed "Running / 0 / 0 / Just now" until a page reload, the
 * header badge stayed "Syncing", and no progress panel appeared: sync history never polled,
 * the job-status query stopped polling on any non-`discovering`/`processing` status, and
 * nothing refreshed the connector when the job finished. These tests drive the hooks with
 * fake timers against an API that reports the sync in flight first and finished later.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';
import {
  connectorKeys,
  connectorSyncKeys,
  useActiveSyncJob,
  useSyncHistory,
  useSyncJobStatus,
} from '@/features/connectors/api';
import type { SyncHistoryEntry } from '@/features/connectors/types';

const CONNECTOR = 'c-1';
const JOB = 's-1';

let queryClient: QueryClient;

function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client: queryClient }, children);
}

function historyRow(status: SyncHistoryEntry['status']): SyncHistoryEntry {
  return {
    syncId: JOB,
    type: 'manual',
    status,
    startedAt: '2026-11-26T10:00:00Z',
    ...(status === 'completed' ? { completedAt: '2026-11-26T10:01:36Z' } : {}),
    stats: status === 'completed' ? { objectsProcessed: 1, errors: 0 } : {},
    triggeredBy: 'u-1',
  };
}

function jobStatus(status: string) {
  return {
    jobId: JOB,
    connectorId: CONNECTOR,
    status,
    progressPct: status === 'completed' ? 100 : 0,
    stats: {},
    createdAt: '2026-11-26T10:00:00Z',
  };
}

/** Route api.get by URL; each handler returns the next scripted value (last one repeats). */
function scriptApi(routes: Record<string, unknown[]>) {
  const calls: Record<string, number> = {};
  vi.mocked(api.get).mockImplementation((async (url: string) => {
    const script = routes[url];
    if (!script) throw new Error(`unexpected GET ${url}`);
    const n = calls[url] ?? 0;
    calls[url] = n + 1;
    return script[Math.min(n, script.length - 1)];
  }) as never);
  return (url: string) => calls[url] ?? 0;
}

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers();
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
});

afterEach(() => {
  queryClient.clear();
  vi.useRealTimers();
});

describe('useSyncHistory', () => {
  it('keeps polling while a row is running and shows the completed row', async () => {
    const callsTo = scriptApi({
      [`connectors/${CONNECTOR}/sync`]: [
        { data: { items: [historyRow('running')] } },
        { data: { items: [historyRow('running')] } },
        { data: { items: [historyRow('completed')] } },
      ],
    });

    const { result } = renderHook(() => useSyncHistory(CONNECTOR), { wrapper });
    await advance(0);
    expect(result.current.data?.[0].status).toBe('running');

    await advance(10_000);
    expect(result.current.data?.[0].status).toBe('completed');
    expect(result.current.data?.[0].stats.objectsProcessed).toBe(1);

    // Every row is terminal: polling stops.
    const settled = callsTo(`connectors/${CONNECTOR}/sync`);
    await advance(60_000);
    expect(callsTo(`connectors/${CONNECTOR}/sync`)).toBe(settled);
  });
});

describe('useSyncJobStatus', () => {
  it('keeps polling a pending job until it is terminal, then stops', async () => {
    const url = `connectors/${CONNECTOR}/sync/${JOB}`;
    const callsTo = scriptApi({
      [url]: [
        { data: jobStatus('pending') },
        { data: jobStatus('processing') },
        { data: jobStatus('completed') },
      ],
    });

    const { result } = renderHook(() => useSyncJobStatus(CONNECTOR, JOB), { wrapper });
    await advance(0);
    expect(result.current.data?.status).toBe('pending');

    await advance(10_000);
    expect(result.current.data?.status).toBe('completed');

    const settled = callsTo(url);
    await advance(60_000);
    expect(callsTo(url)).toBe(settled);
  });
});

describe('useActiveSyncJob', () => {
  it('refreshes the connector and sync history once the job finishes', async () => {
    scriptApi({
      [`connectors/${CONNECTOR}/sync/${JOB}`]: [
        { data: jobStatus('processing') },
        { data: jobStatus('completed') },
      ],
    });
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
    const onTerminal = vi.fn();

    renderHook(() => useActiveSyncJob(CONNECTOR, JOB, onTerminal), { wrapper });
    await advance(0);
    expect(onTerminal).not.toHaveBeenCalled();

    await advance(10_000);
    expect(onTerminal).toHaveBeenCalledTimes(1);
    expect(onTerminal).toHaveBeenCalledWith('completed');
    const keys = invalidateSpy.mock.calls.map(([filters]) => filters?.queryKey);
    expect(keys).toContainEqual(connectorKeys.detail(CONNECTOR));
    expect(keys).toContainEqual(connectorSyncKeys.history(CONNECTOR));

    // Runs once per job, not on every later render or refetch.
    await advance(60_000);
    expect(onTerminal).toHaveBeenCalledTimes(1);
  });

  it('does nothing without an active job', async () => {
    scriptApi({});
    const onTerminal = vi.fn();
    renderHook(() => useActiveSyncJob(CONNECTOR, '', onTerminal), { wrapper });
    await advance(10_000);
    expect(api.get).not.toHaveBeenCalled();
    expect(onTerminal).not.toHaveBeenCalled();
  });
});
