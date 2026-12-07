/**
 * Step evidence hooks — logs, documents, and cross-step log search.
 *
 * These hooks are the single data layer behind BOTH the execution-detail
 * surface and the replay canvas, so the contract details asserted here are the
 * ones the UI depends on to tell four different truths apart:
 *   - "the step produced nothing"      → empty list, retained/complete true
 *   - "the evidence aged out"          → logsExpired / retained false
 *   - "the caller may not read logs"   → 403, never retried
 *   - "the search did not finish"      → complete false, NOT "no matches"
 *
 * They also assert that every server-side parameter (`q`, `order`, `attempt`)
 * is part of the React Query key: those parameters change WHICH rows come back,
 * so sharing a cache entry across them would serve a wrong answer, not a stale
 * one.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { renderHook, act, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';
import { useStepLogs, useStepArtifacts, useExecutionLogSearch } from '../executions';

const PIPELINE = 'pipe-1';
const EXECUTION = 'exec-1';
const STEP = 'transcode_video';

let queryClient: QueryClient;

function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client: queryClient }, children);
}

beforeEach(() => {
  vi.clearAllMocks();
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
});

/** The URL the single api.get call was made with. */
function calledUrl(): string {
  return vi.mocked(api.get).mock.calls[0][0] as string;
}

// useStepLogs

describe('useStepLogs', () => {
  const response = {
    executionId: EXECUTION,
    stepId: STEP,
    attempt: 0,
    logLines: [{ timestamp: 1, message: 'hello', logStream: 's1' }],
    truncated: false,
    nextToken: null,
    order: 'asc',
    logGroup: '/aws/lambda/ex2-dev-pipe-abc-transcode_video',
    logStream: 's1',
    nodeRunId: 'nr-1',
    retentionDays: 30,
    logsExpired: false,
    windowStart: 1,
    windowEnd: 2,
  };

  it('does not query CloudWatch until the caller enables it', () => {
    renderHook(() => useStepLogs(PIPELINE, EXECUTION, STEP), { wrapper });
    expect(api.get).not.toHaveBeenCalled();
  });

  it('requests the step-scoped path with no query string by default', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: response });

    const { result } = renderHook(() => useStepLogs(PIPELINE, EXECUTION, STEP, { enabled: true }), {
      wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(calledUrl()).toBe(`pipelines/${PIPELINE}/executions/${EXECUTION}/steps/${STEP}/logs`);
    expect(result.current.data?.logLines).toHaveLength(1);
  });

  it('pushes attempt, order, q, limit and nextToken to the server', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: response });

    const { result } = renderHook(
      () =>
        useStepLogs(PIPELINE, EXECUTION, STEP, {
          enabled: true,
          attempt: 2,
          order: 'desc',
          q: 'boom',
          nextToken: 'cursor-1',
          limit: 500,
        }),
      { wrapper }
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const url = calledUrl();
    expect(url).toContain('attempt=2');
    expect(url).toContain('order=desc');
    expect(url).toContain('q=boom');
    expect(url).toContain('nextToken=cursor-1');
    expect(url).toContain('limit=500');
  });

  it('sends attempt=0 rather than dropping it as falsy', async () => {
    // Attempt 0 is the FIRST redrive epoch, a real addressable attempt. A
    // truthiness check here would silently serve "latest" instead.
    vi.mocked(api.get).mockResolvedValue({ data: response });

    const { result } = renderHook(
      () => useStepLogs(PIPELINE, EXECUTION, STEP, { enabled: true, attempt: 0 }),
      { wrapper }
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(calledUrl()).toContain('attempt=0');
  });

  it('escapes a query term that would otherwise break the URL', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: response });

    const { result } = renderHook(
      () => useStepLogs(PIPELINE, EXECUTION, STEP, { enabled: true, q: 'a b&c=d' }),
      { wrapper }
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const url = calledUrl();
    expect(url).toContain('q=a+b%26c%3Dd');
  });

  it('caches per parameter set, so a filtered page never reuses an unfiltered one', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: response });

    const { result: plain } = renderHook(
      () => useStepLogs(PIPELINE, EXECUTION, STEP, { enabled: true }),
      { wrapper }
    );
    await waitFor(() => expect(plain.current.isSuccess).toBe(true));

    const { result: filtered } = renderHook(
      () => useStepLogs(PIPELINE, EXECUTION, STEP, { enabled: true, q: 'boom' }),
      { wrapper }
    );
    await waitFor(() => expect(filtered.current.isSuccess).toBe(true));

    expect(vi.mocked(api.get)).toHaveBeenCalledTimes(2);
  });

  it('surfaces the aged-out state distinctly from an empty result', async () => {
    vi.mocked(api.get).mockResolvedValue({
      data: { ...response, logLines: [], logsExpired: true, retentionDays: 14 },
    });

    const { result } = renderHook(() => useStepLogs(PIPELINE, EXECUTION, STEP, { enabled: true }), {
      wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.logLines).toEqual([]);
    expect(result.current.data?.logsExpired).toBe(true);
    expect(result.current.data?.retentionDays).toBe(14);
  });

  it('does not retry a permission failure', async () => {
    vi.mocked(api.get).mockRejectedValue(Object.assign(new Error('forbidden'), { status: 403 }));

    const { result } = renderHook(() => useStepLogs(PIPELINE, EXECUTION, STEP, { enabled: true }), {
      wrapper,
    });

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(vi.mocked(api.get)).toHaveBeenCalledTimes(1);
  });
});

// useStepArtifacts

describe('useStepArtifacts', () => {
  const response = {
    executionId: EXECUTION,
    stepName: STEP,
    attempt: 0,
    retained: true,
    reused: false,
    reusedFromExecutionId: null,
    documents: [
      {
        role: 'output',
        label: 'Output',
        kind: 'structured',
        uri: 's3://b/executions/t/p/e/nodes/n/output.json',
        contentType: 'application/json',
        sizeBytes: 12,
        inline: { ok: true },
      },
      {
        role: 'step_manifest',
        label: 'Step manifest',
        kind: 'structured',
        uri: 's3://b/executions/t/p/e/nodes/n/step.json',
        contentType: 'application/json',
        sizeBytes: 9,
        inline: {},
      },
    ],
    upstream: [{ alias: 'fetch', stepName: 'fetch' }],
  };

  it('fetches on mount — documents are cheap metadata, not a billed scan', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: response });

    const { result } = renderHook(() => useStepArtifacts(PIPELINE, EXECUTION, STEP), {
      wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(calledUrl()).toBe(
      `pipelines/${PIPELINE}/executions/${EXECUTION}/steps/${STEP}/artifacts`
    );
  });

  it('preserves snake_case role tokens verbatim', async () => {
    // Roles are a shared vocabulary with the middleware that writes the
    // document. camelCasing `step_manifest` would break the label lookup.
    vi.mocked(api.get).mockResolvedValue({ data: response });

    const { result } = renderHook(() => useStepArtifacts(PIPELINE, EXECUTION, STEP), {
      wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.documents.map((d) => d.role)).toEqual(['output', 'step_manifest']);
  });

  it('keeps an inline JSON payload untouched', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: response });

    const { result } = renderHook(() => useStepArtifacts(PIPELINE, EXECUTION, STEP), {
      wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.documents[0].inline).toEqual({ ok: true });
  });

  it('reports "recorded but no longer retained" separately from "produced nothing"', async () => {
    vi.mocked(api.get).mockResolvedValue({
      data: { ...response, documents: [], retained: false },
    });

    const { result } = renderHook(() => useStepArtifacts(PIPELINE, EXECUTION, STEP), {
      wrapper,
    });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.documents).toEqual([]);
    expect(result.current.data?.retained).toBe(false);
  });

  it('only asks for the discovery prefix scan when opted in', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: response });

    const { result: off } = renderHook(() => useStepArtifacts(PIPELINE, EXECUTION, STEP), {
      wrapper,
    });
    await waitFor(() => expect(off.current.isSuccess).toBe(true));
    expect(calledUrl()).not.toContain('discover');

    const { result: on } = renderHook(
      () => useStepArtifacts(PIPELINE, EXECUTION, STEP, { discover: true }),
      { wrapper }
    );
    await waitFor(() => expect(on.current.isSuccess).toBe(true));
    expect(vi.mocked(api.get).mock.calls[1][0]).toContain('discover=true');
  });

  it('stays idle without a step id', () => {
    renderHook(() => useStepArtifacts(PIPELINE, EXECUTION, undefined), { wrapper });
    expect(api.get).not.toHaveBeenCalled();
  });
});

// useExecutionLogSearch

describe('useExecutionLogSearch', () => {
  const response = {
    executionId: EXECUTION,
    query: 'boom',
    matches: [
      { stepName: STEP, logStream: 's1', timestamp: '2026-07-28T00:00:00Z', message: 'boom' },
    ],
    matchCount: 1,
    complete: true,
    logGroupsSearched: ['/aws/lambda/ex2-dev-pipe-abc-transcode_video'],
  };

  it('never runs on mount — an Insights scan is billed, so it needs an explicit action', () => {
    renderHook(() => useExecutionLogSearch(PIPELINE, EXECUTION, 'boom'), { wrapper });
    expect(api.get).not.toHaveBeenCalled();
  });

  it('stays idle for a blank query even when enabled', () => {
    renderHook(() => useExecutionLogSearch(PIPELINE, EXECUTION, '   ', { enabled: true }), {
      wrapper,
    });
    expect(api.get).not.toHaveBeenCalled();
  });

  it('URL-encodes the search term', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: response });

    const { result } = renderHook(
      () => useExecutionLogSearch(PIPELINE, EXECUTION, 'a b/c?d', { enabled: true }),
      { wrapper }
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(calledUrl()).toContain('q=a+b%2Fc%3Fd');
  });

  it('carries complete=false through so an unfinished search is not shown as no-matches', async () => {
    vi.mocked(api.get).mockResolvedValue({
      data: { ...response, matches: [], matchCount: 0, complete: false },
    });

    const { result } = renderHook(
      () => useExecutionLogSearch(PIPELINE, EXECUTION, 'boom', { enabled: true }),
      { wrapper }
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.complete).toBe(false);
    expect(result.current.data?.matches).toEqual([]);
  });

  it('keeps a null stepName rather than inventing an attribution', async () => {
    vi.mocked(api.get).mockResolvedValue({
      data: { ...response, matches: [{ ...response.matches[0], stepName: null }] },
    });

    const { result } = renderHook(
      () => useExecutionLogSearch(PIPELINE, EXECUTION, 'boom', { enabled: true }),
      { wrapper }
    );

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data?.matches[0].stepName).toBeNull();
  });

  it('refetch re-runs the same query on demand', async () => {
    vi.mocked(api.get).mockResolvedValue({ data: response });

    const { result } = renderHook(
      () => useExecutionLogSearch(PIPELINE, EXECUTION, 'boom', { enabled: true }),
      { wrapper }
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    await act(async () => {
      await result.current.refetch();
    });
    expect(vi.mocked(api.get)).toHaveBeenCalledTimes(2);
  });
});
