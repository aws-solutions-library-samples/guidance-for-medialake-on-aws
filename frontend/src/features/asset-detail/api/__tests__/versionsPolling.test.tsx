/**
 * The version listing polls while a restore is in flight, so the
 * deck sees the copy register, or the Worker report it failed, without a refresh. It
 * stops polling once the request has settled.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const get = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { get: (...args: unknown[]) => get(...args) },
}));

import { RESTORE_POLL_INTERVAL_MS, useRepresentationVersions } from '../versions';

let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);

const listing = (status?: string) => ({
  data: {
    currentVersionId: 'v2',
    versions: [],
    ...(status
      ? { restoreRequest: { status, versionId: 'v1', requestedAt: '2026-11-22T07:00:00Z' } }
      : {}),
  },
});

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  get.mockReset();
});

afterEach(() => {
  vi.useRealTimers();
  client.clear();
});

describe('useRepresentationVersions polling', () => {
  it('polls while a restore is requested and stops once it completes', async () => {
    get
      .mockResolvedValueOnce(listing('requested'))
      .mockResolvedValueOnce(listing('completed'))
      .mockResolvedValue(listing('completed'));

    const { result } = renderHook(() => useRepresentationVersions('a1', 'rep-1', true), {
      wrapper,
    });
    await waitFor(() => expect(result.current.data?.restoreRequest?.status).toBe('requested'));

    await vi.advanceTimersByTimeAsync(RESTORE_POLL_INTERVAL_MS + 50);
    await waitFor(() => expect(result.current.data?.restoreRequest?.status).toBe('completed'));
    const calls = get.mock.calls.length;

    await vi.advanceTimersByTimeAsync(RESTORE_POLL_INTERVAL_MS * 3);
    expect(get.mock.calls.length).toBe(calls);
  });

  it('does not poll when there is no restore in flight', async () => {
    get.mockResolvedValue(listing());

    renderHook(() => useRepresentationVersions('a1', 'rep-1', true), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1));

    await vi.advanceTimersByTimeAsync(RESTORE_POLL_INTERVAL_MS * 3);
    expect(get).toHaveBeenCalledTimes(1);
  });
});
