/**
 * Downloads API hooks (`/downloads`).
 *
 * `POST downloads` is the one entry point for every download — one asset or many.
 * Job reads poll while a job is active and stop when it settles; a WebSocket
 * notification for the job also invalidates these queries (see
 * `useDownloadNotifications`), so the poll is a fallback rather than the signal.
 */

import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from '@tanstack/react-query';
import { api, ApiError, type ApiResponse } from '@/shared/api';
import { logger } from '@/utils/logger';
import {
  ACTIVE_STATES,
  type DownloadJob,
  type DownloadJobFile,
  type DownloadJobList,
  type DownloadRequest,
  type DownloadUrl,
  type RetrievalTier,
  type StartDownloadResult,
} from '../types';

export const downloadKeys = {
  all: ['downloads'] as const,
  lists: () => [...downloadKeys.all, 'list'] as const,
  list: (limit: number) => [...downloadKeys.lists(), limit] as const,
  /** The profile page's paged history (shares the lists() prefix, so it refreshes too). */
  history: (pageSize: number) => [...downloadKeys.lists(), 'history', pageSize] as const,
  detail: (jobId: string) => [...downloadKeys.all, 'detail', jobId] as const,
  /** The job without its file list (the key a single-job read uses). */
  summary: (jobId: string) => [...downloadKeys.detail(jobId), false] as const,
};

/** Poll faster while bytes move, slower while S3 restores (hours). */
export function pollIntervalFor(job: Pick<DownloadJob, 'state'> | undefined): number | false {
  if (!job || !ACTIVE_STATES.has(job.state)) return false;
  if (job.state === 'restore_required') return false;
  if (job.state === 'restoring') return 60_000;
  // A clip takes MediaConvert tens of seconds to minutes; its completion also arrives
  // as a notification refresh.
  if (job.state === 'rendering') return 10_000;
  return 3_000;
}

export function invalidateDownloads(queryClient: QueryClient, jobId?: string): void {
  void queryClient.invalidateQueries({ queryKey: downloadKeys.lists() });
  if (jobId) void queryClient.invalidateQueries({ queryKey: downloadKeys.detail(jobId) });
}

function logFailure(what: string) {
  return (error: unknown) =>
    logger.error(`[downloads] ${what} failed`, {
      error: ApiError.isApiError(error) ? error.toJSON() : String(error),
    });
}

export async function startDownload(request: DownloadRequest): Promise<StartDownloadResult> {
  const response = await api.post<ApiResponse<StartDownloadResult>>('downloads', request);
  return response.data;
}

export async function mintDownloadUrls(jobId: string): Promise<DownloadUrl[]> {
  const response = await api.post<ApiResponse<{ jobId: string; files: DownloadUrl[] }>>(
    `downloads/${encodeURIComponent(jobId)}/url`
  );
  return response.data.files;
}

export function useStartDownload() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: startDownload,
    onSuccess: (result) => {
      if (result.mode === 'job') {
        queryClient.setQueryData(downloadKeys.summary(result.job.jobId), result.job);
        invalidateDownloads(queryClient);
      }
    },
    onError: logFailure('start'),
  });
}

export function useMintDownloadUrls() {
  return useMutation({ mutationFn: mintDownloadUrls, onError: logFailure('mint urls') });
}

export function useConfirmRestore() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ jobId, tier }: { jobId: string; tier: RetrievalTier }) => {
      const response = await api.post<ApiResponse<{ job: DownloadJob }>>(
        `downloads/${encodeURIComponent(jobId)}/restore`,
        { tier }
      );
      return response.data.job;
    },
    onSuccess: (job) => {
      queryClient.setQueryData(downloadKeys.summary(job.jobId), job);
      invalidateDownloads(queryClient);
    },
    onError: logFailure('confirm restore'),
  });
}

export function useCancelDownload() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (jobId: string) => {
      const response = await api.delete<ApiResponse<{ removed: boolean; job: DownloadJob | null }>>(
        `downloads/${encodeURIComponent(jobId)}`
      );
      return { jobId, ...response.data };
    },
    onSuccess: ({ jobId, removed }) => {
      if (removed) queryClient.removeQueries({ queryKey: downloadKeys.detail(jobId) });
      invalidateDownloads(queryClient, jobId);
    },
    onError: logFailure('cancel'),
  });
}

/** The caller's recent downloads, newest first. Polls while any is active. */
export function useDownloadJobs(limit = 20, enabled = true) {
  return useQuery({
    queryKey: downloadKeys.list(limit),
    queryFn: async () => {
      const response = await api.get<ApiResponse<DownloadJobList>>('downloads', {
        searchParams: { limit },
      });
      return response.data;
    },
    enabled,
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      const intervals = items
        .map(pollIntervalFor)
        .filter((v): v is number => typeof v === 'number');
      return intervals.length ? Math.min(...intervals) : false;
    },
  });
}

export function useDownloadJob(jobId: string | null | undefined, { includeFiles = false } = {}) {
  return useQuery({
    queryKey: [...downloadKeys.detail(jobId ?? ''), includeFiles],
    queryFn: async () => {
      const response = await api.get<ApiResponse<DownloadJob & { files?: DownloadJobFile[] }>>(
        `downloads/${encodeURIComponent(jobId ?? '')}`,
        { searchParams: includeFiles ? { includeFiles: 'true' } : {} }
      );
      return response.data;
    },
    enabled: Boolean(jobId),
    refetchInterval: (query) => pollIntervalFor(query.state.data),
  });
}

/**
 * The caller's whole download history, a page at a time (the profile page). Polls only
 * while a job on the first page is active; older pages have settled.
 */
export function useDownloadHistory(pageSize = 25, enabled = true) {
  return useInfiniteQuery({
    queryKey: downloadKeys.history(pageSize),
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) => {
      const searchParams: Record<string, string | number> = { limit: pageSize };
      if (pageParam) searchParams.cursor = pageParam;
      const response = await api.get<ApiResponse<DownloadJobList>>('downloads', { searchParams });
      return response.data;
    },
    getNextPageParam: (last) => last.nextCursor ?? null,
    enabled,
    refetchInterval: (query) => {
      const first = query.state.data?.pages[0]?.items ?? [];
      const intervals = first
        .map(pollIntervalFor)
        .filter((v): v is number => typeof v === 'number');
      return intervals.length ? Math.min(...intervals) : false;
    },
  });
}
