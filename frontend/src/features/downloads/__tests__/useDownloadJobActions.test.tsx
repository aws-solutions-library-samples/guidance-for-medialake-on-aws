/**
 * useDownloadJobActions — removing a READY download asks first; cancelling an active
 * one does not.
 *
 * Found in post-deployment validation: the ✕ on a ready zip deleted it on one click,
 * with the button's tooltip as the only warning. A prepared zip took minutes to build
 * and may have been shared as a link, so it is a destructive action and gets the
 * platform's confirm dialog. A job still in progress loses nothing the user cannot
 * start again, so cancelling stays one click.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AbilityContext, createAbilityFor } from '@/authorization/ability';
import { createUser } from '@/authorization/__tests__/fixtures';

const del = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', async (orig) => ({
  ...(await orig<typeof import('@/shared/api')>()),
  api: { post: vi.fn(), get: vi.fn(), delete: (...args: unknown[]) => del(...args) },
}));
const confirm = vi.hoisted(() => vi.fn());
vi.mock('@/shared/components/feedback', () => ({ confirm: (o: unknown) => confirm(o) }));
vi.mock('@/shared/toast', () => ({ toast: { error: vi.fn(), info: vi.fn(), success: vi.fn() } }));
vi.mock('@/features/asset-bin/store', () => ({
  useAssetBinActions: () => ({ showActivity: vi.fn() }),
}));

import { useDownloadJobActions } from '../hooks/useDownloadJobActions';
import type { DownloadJob } from '../types';

function wrapper() {
  const ability = createAbilityFor(createUser({ scopes: ['assets:download'] }));
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <AbilityContext.Provider value={ability}>{children}</AbilityContext.Provider>
    </QueryClientProvider>
  );
}

const ready: DownloadJob = {
  jobId: 'j-ready',
  name: 'social-renditions-abc',
  kind: 'zip',
  state: 'ready',
  isActive: false,
  fileCount: 6,
  totalBytes: 28_000_000,
  createdAt: '2026-11-08T00:00:00Z',
} as DownloadJob;
const active: DownloadJob = { ...ready, jobId: 'j-active', state: 'rendering', isActive: true };

describe('useDownloadJobActions.onRemove', () => {
  beforeEach(() => {
    del.mockReset().mockResolvedValue({ data: { removed: true, job: null } });
    confirm.mockReset();
  });

  it('asks before deleting a ready download and deletes when confirmed', async () => {
    confirm.mockResolvedValue(true);
    const { result } = renderHook(() => useDownloadJobActions(), { wrapper: wrapper() });
    await act(async () => {
      await result.current.onRemove(ready);
    });
    expect(confirm).toHaveBeenCalledTimes(1);
    const options = confirm.mock.calls[0]?.[0] as { tone: string; message: string };
    expect(options.tone).toBe('danger');
    expect(options.message).toContain('social-renditions-abc');
    expect(del).toHaveBeenCalledWith('downloads/j-ready');
  });

  it('does nothing when the user declines', async () => {
    confirm.mockResolvedValue(false);
    const { result } = renderHook(() => useDownloadJobActions(), { wrapper: wrapper() });
    await act(async () => {
      await result.current.onRemove(ready);
    });
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(del).not.toHaveBeenCalled();
  });

  it('cancels an in-progress job without asking', async () => {
    const { result } = renderHook(() => useDownloadJobActions(), { wrapper: wrapper() });
    await act(async () => {
      await result.current.onRemove(active);
    });
    expect(confirm).not.toHaveBeenCalled();
    expect(del).toHaveBeenCalledWith('downloads/j-active');
  });
});
