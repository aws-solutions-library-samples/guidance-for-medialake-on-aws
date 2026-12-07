import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', () => ({
  api: { get: mockGet },
}));

import { getFaceIndexErasurePollingInterval, useFaceIndexErasure } from '../api';
import type { FaceIndexErasure } from '../types';

function job(status: string): FaceIndexErasure {
  return {
    erasureJobId: 'erase-1',
    collectionId: 'collection-1',
    status,
    stepCounts: {},
    startedAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    completedAt: '',
  };
}

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(() => useFaceIndexErasure('tenant-1', 'cast'), { wrapper });
}

beforeEach(() => {
  mockGet.mockReset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('useFaceIndexErasure polling', () => {
  it.each(['requested', 'running'])('polls while status is explicitly active: %s', (status) => {
    expect(getFaceIndexErasurePollingInterval(status, false)).toBe(5000);
  });

  it.each([undefined, 'completed', 'cancelled', 'failed', 'unexpected'])(
    'stops for terminal, missing, or unknown status: %s',
    (status) => {
      expect(getFaceIndexErasurePollingInterval(status, false)).toBe(false);
    }
  );

  it('stops on query error even when the last status was active', () => {
    expect(getFaceIndexErasurePollingInterval('running', true)).toBe(false);
  });

  it.each([undefined, 'unexpected'])(
    'rejects a successful response with missing or unknown status: %s',
    async (status) => {
      mockGet.mockResolvedValue({ data: { ...job('running'), status } });
      const result = setup();

      await waitFor(() => expect(result.result.current.isError).toBe(true));
      expect(result.result.current.data).toBeUndefined();
      expect(result.result.current.error).toEqual(expect.any(Error));
      expect(mockGet).toHaveBeenCalledOnce();
      result.unmount();
    }
  );

  it('stops scheduled polling after an active job request fails', async () => {
    vi.useFakeTimers();
    mockGet
      .mockResolvedValueOnce({ data: job('running') })
      .mockRejectedValueOnce(new Error('temporary failure'));
    const result = setup();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(mockGet).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(mockGet).toHaveBeenCalledTimes(2);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000);
    });
    expect(mockGet).toHaveBeenCalledTimes(2);
    expect(result.result.current.isRefetchError).toBe(true);
    expect(result.result.current.error).toEqual(expect.any(Error));
    result.unmount();
  });

  it('permits an explicit refetch after an error', async () => {
    mockGet
      .mockRejectedValueOnce(new Error('temporary failure'))
      .mockResolvedValueOnce({ data: job('completed') });
    const result = setup();

    await waitFor(() => expect(result.result.current.isError).toBe(true));
    await act(async () => {
      await result.result.current.refetch();
    });

    await waitFor(() => expect(result.result.current.data?.status).toBe('completed'));
    expect(mockGet).toHaveBeenCalledTimes(2);
  });
});
