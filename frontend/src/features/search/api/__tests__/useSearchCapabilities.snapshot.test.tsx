/**
 * useSearchCapabilities seeds from the persisted snapshot: the query is settled
 * on first render (so the search page's gate opens) while the network answer
 * replaces it in the background and refreshes the snapshot.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const session = { user: { id: 'u-1', tenantId: 't-1' } };
vi.mock('@/features/auth/store/authStore', () => ({ getAuthSession: () => session }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
let resolveGet: (v: unknown) => void = () => {};
const get = vi.fn(
  (): Promise<unknown> =>
    new Promise((resolve) => {
      resolveGet = resolve;
    })
);
vi.mock('@/shared/api', () => ({ api: { get: () => get() } }));

import { useSearchCapabilities } from '../index';
import { readCapabilitiesSnapshot, writeCapabilitiesSnapshot } from '../capabilitiesSnapshot';

const wrap = () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
};

describe('useSearchCapabilities snapshot seeding', () => {
  beforeEach(() => {
    localStorage.clear();
    get.mockClear();
  });
  afterEach(() => localStorage.clear());

  it('is settled from a stale snapshot immediately and refetches in the background', async () => {
    writeCapabilitiesSnapshot(undefined, { targets: ['asset'] } as never, Date.now() - 10 * 60_000);
    const { result } = renderHook(() => useSearchCapabilities(), { wrapper: wrap() });
    expect(result.current.status).toBe('success');
    expect(result.current.data).toEqual({ targets: ['asset'] });
    await waitFor(() => expect(result.current.isFetching).toBe(true));
    resolveGet({ data: { targets: ['asset', 'moment'] } });
    await waitFor(() => expect(result.current.data).toEqual({ targets: ['asset', 'moment'] }));
    expect(readCapabilitiesSnapshot(undefined)?.data).toEqual({ targets: ['asset', 'moment'] });
  });

  it('does not refetch a fresh snapshot', async () => {
    writeCapabilitiesSnapshot('p-1', { targets: ['asset'] } as never, Date.now());
    const { result } = renderHook(() => useSearchCapabilities({ profileId: 'p-1' }), {
      wrapper: wrap(),
    });
    expect(result.current.status).toBe('success');
    await new Promise((r) => setTimeout(r, 20));
    expect(get).not.toHaveBeenCalled();
  });

  it('is pending without a snapshot (previous behaviour)', () => {
    const { result } = renderHook(() => useSearchCapabilities(), { wrapper: wrap() });
    expect(result.current.status).toBe('pending');
  });
});
