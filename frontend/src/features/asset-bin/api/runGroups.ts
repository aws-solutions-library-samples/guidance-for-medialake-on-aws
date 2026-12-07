/**
 * Run Group API Hooks
 *
 * Eligibility resolution (POST pipelines/runnable), run-group launch
 * (POST pipelines/run-groups), the caller's run list (GET pipelines/run-groups) and
 * dismissing from it, live status (GET pipelines/run-groups/{id}) and failed-start retry. Responses are wrapped `{ data, meta }` with
 * snake_case→camelCase conversion at the API boundary, so all fields
 * arrive camelCase.
 */

import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type InfiniteData,
  type QueryClient,
} from '@tanstack/react-query';
import { api } from '@/shared/api';
import { toLaunchSubject } from '../utils/toBinItem';
import { RUN_GROUP_PAGE_SIZE } from '../types';
import type {
  ActiveRunGroup,
  BinItem,
  CreateRunGroupInput,
  CreateRunGroupResponse,
  RetryFailedStartsResponse,
  RunGroupDetail,
  RunGroupListItem,
  RunGroupListPage,
  RunnablePipelinesResponse,
} from '../types';

// Query Keys

export const runGroupKeys = {
  all: ['pipelines', 'run-groups'] as const,
  /** The caller's own run list (one key: the server decides whose). */
  list: () => ['pipelines', 'run-groups', { list: 'mine' }] as const,
  detail: (runGroupId: string) => ['pipelines', 'run-groups', runGroupId] as const,
  runnable: (subjectKeys: string[], environmentId?: string) =>
    ['pipelines', 'runnable', { subjectKeys, environmentId }] as const,
};

// Hooks

/**
 * Resolve which pipelines can run on the given bin items, optionally scoped to an
 * environment. POST (not GET) because the subject list can be large. Each item is sent
 * as a launch subject: its ref, provenance and owning asset type.
 */
export function useRunnablePipelines(items: BinItem[], environmentId?: string) {
  const subjectKeys = items.map((item) => item.refKey);

  return useQuery({
    queryKey: runGroupKeys.runnable(subjectKeys, environmentId),
    queryFn: async () => {
      const response = await api.post<{ data: RunnablePipelinesResponse }>('pipelines/runnable', {
        subjects: items.map(toLaunchSubject),
        ...(environmentId ? { environmentId } : {}),
      });
      return response.data;
    },
    enabled: items.length > 0,
    staleTime: 30 * 1000,
  });
}

type RunGroupListData = InfiniteData<RunGroupListPage, unknown>;

/** A list row as the progress panel takes it (`startedAt` in epoch ms). */
export function toActiveRunGroup(item: RunGroupListItem): ActiveRunGroup {
  const startedAt = Date.parse(item.createdAt);
  return {
    runGroupId: item.runGroupId,
    pipelineId: item.pipelineId,
    pipelineName: item.pipelineName,
    totalSubjects: item.totalSubjects,
    ...(Number.isNaN(startedAt) ? {} : { startedAt }),
  };
}

/**
 * The caller's run groups, newest first, a page at a time (the Activity side). Read
 * from the server, so the list is the same on every device. Polls while a group on
 * the first page is still open, so the running count and states settle on their own.
 */
export function useRunGroupList(enabled = true) {
  return useInfiniteQuery({
    queryKey: runGroupKeys.list(),
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) => {
      const searchParams: Record<string, string | number> = { limit: RUN_GROUP_PAGE_SIZE };
      if (pageParam) searchParams.cursor = pageParam;
      const response = await api.get<{ data: RunGroupListPage }>('pipelines/run-groups', {
        searchParams,
      });
      return response.data;
    },
    getNextPageParam: (last) => last.nextCursor ?? null,
    enabled,
    refetchInterval: (query) =>
      query.state.data?.pages[0]?.items.some((g) => g.batchState === 'open') ? 15_000 : false,
  });
}

/** Every loaded row, de-duplicated (a launch can land on page one and page two). */
export function runGroupListItems(data: RunGroupListData | undefined): RunGroupListItem[] {
  const seen = new Set<string>();
  const out: RunGroupListItem[] = [];
  for (const page of data?.pages ?? []) {
    for (const item of page.items) {
      if (seen.has(item.runGroupId)) continue;
      seen.add(item.runGroupId);
      out.push(item);
    }
  }
  return out;
}

function updateList(
  queryClient: QueryClient,
  update: (items: RunGroupListItem[]) => RunGroupListItem[]
): void {
  queryClient.setQueryData<RunGroupListData>(runGroupKeys.list(), (data) => {
    if (!data || data.pages.length === 0) return data;
    const [first, ...rest] = data.pages;
    return { ...data, pages: [{ ...first, items: update(first.items) }, ...rest] };
  });
}

/**
 * Take a run group off the caller's list, on every device (POST …/{id}/dismiss). The
 * row goes at once; it comes back if the server refuses. The run group itself stays.
 */
export function useDismissRunGroup() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (runGroupId: string) => {
      await api.post(`pipelines/run-groups/${encodeURIComponent(runGroupId)}/dismiss`);
      return runGroupId;
    },
    onMutate: async (runGroupId) => {
      await queryClient.cancelQueries({ queryKey: runGroupKeys.list() });
      const previous = queryClient.getQueryData<RunGroupListData>(runGroupKeys.list());
      queryClient.setQueryData<RunGroupListData>(runGroupKeys.list(), (data) =>
        data
          ? {
              ...data,
              pages: data.pages.map((page) => ({
                ...page,
                items: page.items.filter((g) => g.runGroupId !== runGroupId),
              })),
            }
          : data
      );
      return { previous };
    },
    onError: (_error, _runGroupId, context) => {
      if (context?.previous) queryClient.setQueryData(runGroupKeys.list(), context.previous);
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: runGroupKeys.list() });
    },
  });
}

/**
 * Launch a run group: POST pipelines/run-groups with the frozen pipeline,
 * environment, target subjects and the trigger-form values.
 */
export function useCreateRunGroup() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: CreateRunGroupInput) => {
      const response = await api.post<{ data: CreateRunGroupResponse }>(
        'pipelines/run-groups',
        input
      );
      return response.data;
    },
    onSuccess: (data) => {
      // The run list shows the new group at once, then re-reads the server's.
      updateList(queryClient, (items) => [
        {
          runGroupId: data.runGroupId,
          pipelineId: data.pipelineId,
          pipelineName: data.pipelineName,
          totalSubjects: data.totalSubjects,
          createdAt: data.createdAt || new Date().toISOString(),
          batchState: 'open',
          terminalCount: 0,
          settledAt: null,
        },
        ...items.filter((g) => g.runGroupId !== data.runGroupId),
      ]);
      void queryClient.invalidateQueries({ queryKey: runGroupKeys.list() });
      // Seed the detail cache so the progress panel renders instantly.
      queryClient.setQueryData<RunGroupDetail>(runGroupKeys.detail(data.runGroupId), {
        runGroupId: data.runGroupId,
        pipelineId: data.pipelineId,
        pipelineName: data.pipelineName,
        environmentId: data.environmentId,
        totalSubjects: data.totalSubjects,
        subjects: data.subjects,
        counts: { pending: data.totalSubjects, started: 0, failedStart: 0 },
        executionCounts: {
          running: 0,
          succeeded: 0,
          failed: 0,
          timedOut: 0,
          aborted: 0,
          cached: 0,
        },
      });
    },
  });
}

/**
 * Fetch a run group's live start/execution counts.
 * `refetchInterval` is configurable so callers can poll while degraded
 * (WS down) or while the group has not fully started.
 */
export function useRunGroup(
  runGroupId: string | null | undefined,
  opts?: { refetchInterval?: number | false }
) {
  return useQuery({
    queryKey: runGroupKeys.detail(runGroupId ?? ''),
    queryFn: async () => {
      const response = await api.get<{ data: RunGroupDetail }>(
        `pipelines/run-groups/${runGroupId}`
      );
      return response.data;
    },
    enabled: Boolean(runGroupId),
    refetchInterval: opts?.refetchInterval ?? false,
  });
}

/**
 * Retry subjects whose executions failed to start.
 * Invalidates the run-group detail query on success.
 */
export function useRetryFailedStarts() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (runGroupId: string) => {
      const response = await api.post<{ data: RetryFailedStartsResponse }>(
        `pipelines/run-groups/${runGroupId}/retry-failed`
      );
      return response.data;
    },
    onSuccess: (data) => {
      void queryClient.invalidateQueries({ queryKey: runGroupKeys.detail(data.runGroupId) });
    },
  });
}
