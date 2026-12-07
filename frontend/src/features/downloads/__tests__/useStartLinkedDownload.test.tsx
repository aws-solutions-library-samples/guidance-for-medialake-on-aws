import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ApiError } from '@/shared/api';

const post = vi.fn();
vi.mock('@/shared/api', async (orig) => ({
  ...(await orig<typeof import('@/shared/api')>()),
  api: { post: (...args: unknown[]) => post(...args), get: vi.fn(), delete: vi.fn() },
}));
const toast = vi.hoisted(() => ({ error: vi.fn(), info: vi.fn(), warning: vi.fn() }));
vi.mock('@/shared/toast', () => ({ toast }));
const showActivity = vi.fn();
vi.mock('@/features/asset-bin/store', () => ({ useAssetBinActions: () => ({ showActivity }) }));
const triggerDownloads = vi.fn();
vi.mock('../utils/triggerDownload', () => ({
  triggerDownloads: (f: unknown) => triggerDownloads(f),
}));

import { useStartLinkedDownload } from '../hooks/useStartLinkedDownload';
import { downloadJobFromUrl } from '../hooks/useActivityDeepLink';

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}
const apiError = (status: number) =>
  new ApiError({ status, error: { message: 'x', code: 'DOWNLOAD_CONFLICT' } } as never);

describe('downloadJobFromUrl', () => {
  it('reads the Download action link and older /me?download= links', () => {
    expect(downloadJobFromUrl('/?download=job-9')).toBe('job-9');
    expect(downloadJobFromUrl('/me?download=job-9')).toBe('job-9');
    expect(downloadJobFromUrl('/?activity=job-9')).toBeNull();
    expect(downloadJobFromUrl('/assets/a1')).toBeNull();
  });
});

describe('useStartLinkedDownload', () => {
  beforeEach(() => {
    post.mockReset();
    triggerDownloads.mockReset();
    showActivity.mockReset();
    toast.error.mockReset();
  });

  it('mints the URL at the click and starts the download in place', async () => {
    // Found on a test deployment: "Download" in a notification took the user to /me instead.
    post.mockResolvedValue({ data: { files: [{ url: 'https://s/z', filename: 'z.zip' }] } });
    const { result } = renderHook(() => useStartLinkedDownload(), { wrapper });
    let outcome;
    await act(async () => {
      outcome = await result.current('job-9');
    });
    expect(post.mock.calls[0][0]).toBe('downloads/job-9/url');
    expect(triggerDownloads).toHaveBeenCalledWith([{ url: 'https://s/z', filename: 'z.zip' }]);
    expect(outcome).toBe('started');
    expect(showActivity).not.toHaveBeenCalled();
  });

  it.each([409, 404])(
    'opens Activity on the job when it cannot be downloaded (%i)',
    async (status) => {
      post.mockRejectedValue(apiError(status));
      const { result } = renderHook(() => useStartLinkedDownload(), { wrapper });
      await act(async () => {
        await result.current('job-9');
      });
      expect(showActivity).toHaveBeenCalledWith('job-9');
      expect(toast.error).not.toHaveBeenCalled();
    }
  );

  it('reports any other failure', async () => {
    post.mockRejectedValue(apiError(500));
    const { result } = renderHook(() => useStartLinkedDownload(), { wrapper });
    await act(async () => {
      await result.current('job-9');
    });
    expect(toast.error).toHaveBeenCalled();
    expect(showActivity).not.toHaveBeenCalled();
  });
});
