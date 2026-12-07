import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AbilityContext, createAbilityFor } from '@/authorization/ability';
import { createUser } from '@/authorization/__tests__/fixtures';

const post = vi.fn();
vi.mock('@/shared/api', async (orig) => ({
  ...(await orig<typeof import('@/shared/api')>()),
  api: { post: (...args: unknown[]) => post(...args), get: vi.fn(), delete: vi.fn() },
}));
const toast = vi.hoisted(() => ({
  info: vi.fn(),
  warning: vi.fn(),
  error: vi.fn(),
  success: vi.fn(),
}));
vi.mock('@/shared/toast', () => ({ toast }));
const triggerDownloads = vi.fn();
vi.mock('../utils/triggerDownload', () => ({
  triggerDownloads: (f: unknown) => triggerDownloads(f),
}));

const bin = vi.hoisted(() => ({
  isOpen: false,
  view: 'bin' as string,
  activityFocusId: null as string | null,
}));
vi.mock('@/features/asset-bin/store', () => ({
  useAssetBinActions: () => ({
    showActivity: (id: string | null = null) =>
      Object.assign(bin, { isOpen: true, view: 'activity', activityFocusId: id }),
  }),
}));

import { useDownloads } from '../hooks/useDownloads';
import { downloadsStore } from '../store/downloadsStore';
import { downloadKeys } from '../api';

let client: QueryClient;
function wrapper(scopes: string[]) {
  const ability = createAbilityFor(createUser({ scopes }));
  client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <AbilityContext.Provider value={ability}>{children}</AbilityContext.Provider>
    </QueryClientProvider>
  );
}

const restoreJob = {
  jobId: 'j1',
  name: 'Cold',
  kind: 'zip',
  state: 'restore_required',
  isActive: true,
  fileCount: 1,
  totalBytes: 10,
  createdAt: '2026-11-02T00:00:00Z',
  restore: { required: true, tiers: [{ tier: 'Standard', minMinutes: 180, maxMinutes: 300 }] },
};

describe('useDownloads', () => {
  beforeEach(() => {
    post.mockReset();
    triggerDownloads.mockReset();
    Object.values(toast).forEach((fn) => fn.mockReset());
    downloadsStore.actions().reset();
    Object.assign(bin, { isOpen: false, view: 'bin', activityFocusId: null });
  });

  it('starts a direct download straight from the response', async () => {
    post.mockResolvedValue({
      data: { mode: 'direct', files: [{ url: 'https://s/a', filename: 'a.mov' }], rejected: [] },
    });
    const { result } = renderHook(() => useDownloads(), { wrapper: wrapper(['assets:download']) });
    await act(() => result.current.download([{ assetId: 'a1' }]));
    expect(post).toHaveBeenCalledWith('downloads', { items: [{ assetId: 'a1' }] });
    expect(triggerDownloads).toHaveBeenCalledWith([{ url: 'https://s/a', filename: 'a.mov' }]);
    expect(toast.info).not.toHaveBeenCalled();
  });

  it('tells the user a zip is being prepared and offers Activity, never auto-opening it', async () => {
    post.mockResolvedValue({
      data: { mode: 'job', job: { ...restoreJob, state: 'queued' }, rejected: [] },
    });
    const { result } = renderHook(() => useDownloads(), { wrapper: wrapper(['assets:download']) });
    await act(() =>
      result.current.download([{ assetId: 'a1' }, { assetId: 'a2' }], { includeMetadata: true })
    );
    expect(post.mock.calls[0][1]).toMatchObject({ includeMetadata: true });
    // Primed under the single-job key, so Activity shows the job at once.
    expect(client.getQueryData(downloadKeys.summary('j1'))).toMatchObject({ state: 'queued' });
    expect(triggerDownloads).not.toHaveBeenCalled();
    expect(bin.isOpen).toBe(false);
    const [, options] = toast.info.mock.calls[0];
    expect(options.action.label).toBe('View in Activity');
    options.action.onClick();
    expect(bin).toMatchObject({ isOpen: true, view: 'activity', activityFocusId: 'j1' });
  });

  const decision = {
    mode: 'restore_required',
    name: 'Cold',
    fileCount: 2,
    archivedCount: 1,
    totalBytes: 10,
    restore: restoreJob.restore,
    rejected: [],
  };

  it('asks for the restore decision with the request itself, creating nothing', async () => {
    post.mockResolvedValue({ data: decision });
    const { result } = renderHook(() => useDownloads(), {
      wrapper: wrapper(['assets:download', 'assets:restore']),
    });
    expect(result.current.canRestore).toBe(true);
    await act(() =>
      result.current.download([{ assetId: 'a1' }, { assetId: 'a2' }], { includeMetadata: true })
    );
    expect(downloadsStore.getState().restorePrompt).toEqual({
      kind: 'selection',
      items: [{ assetId: 'a1' }, { assetId: 'a2' }],
      options: { includeMetadata: true },
      restore: restoreJob.restore,
      archivedCount: 1,
      returnFocus: null,
    });
    expect(toast.info).not.toHaveBeenCalled();
  });

  it('remembers the focused control to return to, captured before the request', async () => {
    post.mockResolvedValue({ data: decision });
    const button = document.createElement('button');
    document.body.appendChild(button);
    button.focus();
    const { result } = renderHook(() => useDownloads(), {
      wrapper: wrapper(['assets:download', 'assets:restore']),
    });
    await act(() => result.current.download([{ assetId: 'a1' }]));
    expect(downloadsStore.getState().restorePrompt?.returnFocus).toBe(button);
    button.remove();
  });

  it('still prompts for an older job waiting in restore_required', async () => {
    post.mockResolvedValue({ data: { mode: 'job', job: restoreJob, rejected: [] } });
    const { result } = renderHook(() => useDownloads(), {
      wrapper: wrapper(['assets:download', 'assets:restore']),
    });
    await act(() => result.current.download([{ assetId: 'a1' }]));
    expect(downloadsStore.getState().restorePrompt).toMatchObject({
      kind: 'job',
      job: { jobId: 'j1' },
    });
  });

  it('explains instead of prompting when the user may not restore', async () => {
    post.mockResolvedValue({ data: decision });
    const { result } = renderHook(() => useDownloads(), { wrapper: wrapper(['assets:download']) });
    await act(() => result.current.download([{ assetId: 'a1' }]));
    expect(downloadsStore.getState().restorePrompt).toBeNull();
    expect(toast.warning).toHaveBeenCalled();
  });

  it('does nothing without assets:download', async () => {
    const { result } = renderHook(() => useDownloads(), { wrapper: wrapper(['assets:read']) });
    expect(result.current.canDownload).toBe(false);
    await act(() => result.current.download([{ assetId: 'a1' }]));
    expect(post).not.toHaveBeenCalled();
  });

  it('reports a failed mint for a reused zip instead of failing silently', async () => {
    post
      .mockResolvedValueOnce({
        data: { mode: 'job', job: { ...restoreJob, state: 'ready' }, rejected: [] },
      })
      .mockRejectedValueOnce(new Error('expired'));
    const { result } = renderHook(() => useDownloads(), { wrapper: wrapper(['assets:download']) });
    await act(() => result.current.download([{ assetId: 'a1' }, { assetId: 'a2' }]));
    await vi.waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(triggerDownloads).not.toHaveBeenCalled();
  });

  it('reports skipped items and server errors', async () => {
    post.mockResolvedValueOnce({
      data: {
        mode: 'direct',
        files: [{ url: 'https://s/a', filename: 'a' }],
        rejected: [{ assetId: 'x', code: 'FORBIDDEN', reason: 'not authorized' }],
      },
    });
    const { result } = renderHook(() => useDownloads(), { wrapper: wrapper(['assets:download']) });
    await act(() => result.current.download([{ assetId: 'a1' }, { assetId: 'x' }]));
    expect(toast.warning).toHaveBeenCalled();

    post.mockRejectedValueOnce(new Error('boom'));
    await act(() => result.current.download([{ assetId: 'a1' }]));
    expect(toast.error).toHaveBeenCalled();
  });
});
