/**
 * `useFieldIndexStates`: reads the indexes service's reconcile record for the block's
 * namespace, refreshes while a field is pending and stops once every field is settled.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

import { ApiError } from '@/shared/api';

const { reads } = vi.hoisted(() => ({
  reads: { urls: [] as string[], answers: [] as Array<unknown | Error> },
}));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      get: vi.fn(async (url: string) => {
        reads.urls.push(url);
        const answer = reads.answers.length > 1 ? reads.answers.shift() : reads.answers[0];
        if (answer instanceof Error) throw answer;
        return { data: answer };
      }),
    },
  };
});

// A short interval so the test watches real refetches instead of faking the clock.
vi.mock('../../indexReadiness', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../indexReadiness')>()),
  PENDING_REFETCH_MS: 15,
}));

import type { BlockIndexState } from '../../types';
import { useFieldIndexStates } from '../index';

const FLAG = { fieldId: 'f', type: 'string', searchable: true, filterable: false, sortable: false };
const BLOCK: BlockIndexState = {
  blockId: 'blk-1',
  namespace: 'custom.rights',
  kind: 'asset',
  family: 'assets',
  revision: 4,
  flaggedPaths: { 'custom.rights.title': FLAG },
  introducedAt: {},
  budget: null,
};

function record(state: 'pending' | 'applied' | 'failed') {
  return {
    family: 'assets',
    namespace: 'custom.rights',
    indexState: 'active',
    revision: 4,
    lastRunAt: null,
    paths: { title: { state, ...(state === 'failed' ? { reason: 'no room' } : {}) } },
  };
}

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  reads.urls = [];
  reads.answers = [];
});

describe('useFieldIndexStates', () => {
  it('asks the indexes service for the block namespace in its family', async () => {
    reads.answers = [record('applied')];
    const { result } = renderHook(() => useFieldIndexStates(BLOCK), { wrapper });
    await waitFor(() => expect(result.current.states).toBeDefined());
    expect(reads.urls[0]).toBe('indexes/content-indexes/assets/paths?namespace=custom.rights');
    expect(result.current.states?.['custom.rights.title']).toEqual({ state: 'applied' });
  });

  it('refreshes while a field is pending and stops once it is applied', async () => {
    reads.answers = [record('pending'), record('pending'), record('applied')];
    const { result } = renderHook(() => useFieldIndexStates(BLOCK), { wrapper });
    await waitFor(() =>
      expect(result.current.states?.['custom.rights.title']).toEqual({ state: 'applied' })
    );
    expect(result.current.isPolling).toBe(false);
    const settled = reads.urls.length;
    expect(settled).toBeGreaterThanOrEqual(3);
    await new Promise((resolve) => setTimeout(resolve, 120));
    expect(reads.urls.length).toBe(settled);
  });

  it('stops on a failed field, which is settled', async () => {
    reads.answers = [record('failed')];
    const { result } = renderHook(() => useFieldIndexStates(BLOCK), { wrapper });
    await waitFor(() => expect(result.current.states).toBeDefined());
    expect(result.current.states?.['custom.rights.title']).toEqual({
      state: 'failed',
      reason: 'no room',
    });
    const settled = reads.urls.length;
    await new Promise((resolve) => setTimeout(resolve, 120));
    expect(reads.urls.length).toBe(settled);
  });

  it('reads nothing for a caller without access or a block with no family', async () => {
    const { result } = renderHook(() => useFieldIndexStates(BLOCK, false), { wrapper });
    renderHook(() => useFieldIndexStates({ ...BLOCK, family: null }), { wrapper });
    await new Promise((resolve) => setTimeout(resolve, 40));
    expect(reads.urls).toEqual([]);
    expect(result.current.states).toBeUndefined();
  });

  it('gives no states and does not poll when the tenant has no record yet', async () => {
    reads.answers = [
      new ApiError({ status: 404, error: { code: 'NOT_FOUND', message: 'x' } } as never),
    ];
    const { result } = renderHook(() => useFieldIndexStates(BLOCK), { wrapper });
    await waitFor(() => expect(reads.urls.length).toBe(1));
    await new Promise((resolve) => setTimeout(resolve, 120));
    expect(reads.urls.length).toBe(1);
    expect(result.current.states).toBeUndefined();
    expect(result.current.isPolling).toBe(false);
  });
});
