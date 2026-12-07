/**
 * Following a render: the editor says when it is done, and why it failed.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const m = vi.hoisted(() => ({ get: vi.fn() }));

vi.mock('@/shared/api', () => ({
  api: { get: m.get, post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));
vi.mock('@tanstack/react-query', () => ({
  useQuery: (config: unknown) => config,
  useMutation: () => ({}),
  useQueryClient: () => ({ invalidateQueries: vi.fn() }),
}));
vi.mock('../../api/segments', () => ({}));
vi.mock('../../api/segment-write', () => ({ asStaleBase: vi.fn() }));
vi.mock('../cropPlanModel', () => ({}));

import {
  readRenderOutcome,
  renderFailureMessage,
  RENDER_WATCH_MS,
  useRenderOutcome,
} from '../useCropPlan';

const useOutcomeQueryFn = () => () => readRenderOutcome('rg1');

const group = (over: Record<string, unknown> = {}) => ({
  data: {
    counts: { pending: 0, started: 1, failedStart: 0 },
    executionCounts: { running: 0, succeeded: 0, failed: 0, timedOut: 0, aborted: 0 },
    subjects: [{ executionId: 'ex1', status: 'started' }],
    ...over,
  },
});

describe('renderFailureMessage', () => {
  it('names the failed step, without the SDK framing', () => {
    expect(
      renderFailureMessage([
        { stepName: 'source_media_info', status: 'succeeded' },
        {
          stepName: 'reframe_submit',
          status: 'failed',
          errorMessage:
            'MediaConvert rejected the job settings: An error occurred (BadRequestException) when calling the CreateJob operation: /inputs/0/crop/width: Should be a multiple of 2',
        },
      ])
    ).toBe(
      'MediaConvert rejected the job settings: /inputs/0/crop/width: Should be a multiple of 2'
    );
  });

  it('is null when no step says why', () => {
    expect(
      renderFailureMessage([{ stepName: 'x', status: 'failed', errorMessage: null }])
    ).toBeNull();
  });

  it('shortens a long message', () => {
    const message = renderFailureMessage([
      { stepName: 'x', status: 'failed', errorMessage: 'a'.repeat(500) },
    ]);
    expect(message).toHaveLength(300);
  });
});

describe('useRenderOutcome', () => {
  beforeEach(() => m.get.mockReset());

  function useWatch(at: number, onSettled = vi.fn()) {
    const config = useRenderOutcome({ runGroupId: 'rg1', at }, onSettled) as unknown as {
      queryFn: () => Promise<unknown>;
    };
    return { queryFn: config.queryFn, onSettled };
  }

  it('reports a settled render once, from the query', async () => {
    m.get.mockResolvedValueOnce(
      group({ executionCounts: { running: 0, succeeded: 1, failed: 0, timedOut: 0, aborted: 0 } })
    );
    const { queryFn, onSettled } = useWatch(Date.now());
    await queryFn();
    expect(onSettled).toHaveBeenCalledWith({ state: 'succeeded' });
  });

  it('keeps quiet while running, and gives up after the watch window', async () => {
    const running = group({
      executionCounts: { running: 1, succeeded: 0, failed: 0, timedOut: 0, aborted: 0 },
    });
    m.get.mockResolvedValue(running);
    const fresh = useWatch(Date.now());
    await fresh.queryFn();
    expect(fresh.onSettled).not.toHaveBeenCalled();
    const old = useWatch(Date.now() - RENDER_WATCH_MS - 1);
    await old.queryFn();
    expect(old.onSettled).toHaveBeenCalledWith({ state: 'gave_up' });
  });
});

describe('readRenderOutcome', () => {
  beforeEach(() => m.get.mockReset());

  it('is running while the execution runs', async () => {
    m.get.mockResolvedValueOnce(
      group({ executionCounts: { running: 1, succeeded: 0, failed: 0, timedOut: 0, aborted: 0 } })
    );
    await expect(useOutcomeQueryFn()()).resolves.toEqual({ state: 'running' });
  });

  it('succeeds when every execution succeeded', async () => {
    m.get.mockResolvedValueOnce(
      group({ executionCounts: { running: 0, succeeded: 1, failed: 0, timedOut: 0, aborted: 0 } })
    );
    await expect(useOutcomeQueryFn()()).resolves.toEqual({ state: 'succeeded' });
  });

  it('fails with the failed step message from the timeline', async () => {
    m.get
      .mockResolvedValueOnce(
        group({ executionCounts: { running: 0, succeeded: 0, failed: 1, timedOut: 0, aborted: 0 } })
      )
      .mockResolvedValueOnce({
        data: {
          timeline: [{ stepName: 'reframe_submit', status: 'failed', errorMessage: 'bad crop' }],
        },
      });
    await expect(useOutcomeQueryFn()()).resolves.toEqual({ state: 'failed', message: 'bad crop' });
    expect(m.get).toHaveBeenLastCalledWith('pipelines/executions/ex1/timeline');
  });

  it('fails without a reason when the timeline cannot be read', async () => {
    m.get
      .mockResolvedValueOnce(
        group({ executionCounts: { running: 0, succeeded: 0, failed: 0, timedOut: 1, aborted: 0 } })
      )
      .mockRejectedValueOnce(new Error('403'));
    await expect(useOutcomeQueryFn()()).resolves.toEqual({ state: 'failed', message: null });
  });

  it('counts a start that failed as a failure', async () => {
    m.get.mockResolvedValueOnce(
      group({
        counts: { pending: 0, started: 0, failedStart: 1 },
        subjects: [{ status: 'failed_start' }],
      })
    );
    await expect(useOutcomeQueryFn()()).resolves.toEqual({ state: 'failed', message: null });
  });
});
