import { describe, expect, it, vi } from 'vitest';

vi.mock('@/shared/realtime', () => ({ useRealtimeChannel: vi.fn() }));
vi.mock('../api/runGroups', () => ({ runGroupKeys: { detail: vi.fn() }, useRunGroup: vi.fn() }));

import { applyStatusToCache } from './useRunGroupLive';
import type { RunGroupDetail } from '../types';

const segment = {
  kind: 'asset_segment' as const,
  assetId: 'shared',
  extent: {
    kind: 'time_range' as const,
    timeRange: { start_time: { value: 1, rate: 1 }, duration: { value: 2, rate: 1 } },
  },
};

const base: RunGroupDetail = {
  runGroupId: 'rg-1',
  pipelineId: 'p-1',
  pipelineName: 'Portrait',
  environmentId: 'dev',
  totalSubjects: 3,
  subjects: [
    {
      ref: { kind: 'asset', assetId: 'shared' },
      refKey: 'ASSET#shared',
      assetType: 'video',
      status: 'pending',
    },
    {
      ref: { kind: 'entity', entityId: 'shared' },
      refKey: 'ENTITY#shared',
      status: 'pending',
      executionId: 'exec-entity',
    },
    { ref: segment, refKey: 'ASEG#shared#T#x', status: 'started', executionId: 'exec-seg' },
  ],
  counts: { pending: 2, started: 1, failedStart: 0 },
  executionCounts: { running: 0, succeeded: 0, failed: 0, timedOut: 0, aborted: 0, cached: 0 },
} as RunGroupDetail;

describe('applyStatusToCache', () => {
  it('updates an entity row from a frame carrying only executionId', () => {
    const next = applyStatusToCache(base, {
      type: 'execution.status',
      executionId: 'exec-entity',
      status: 'running',
    });
    expect(next.subjects[1]).toMatchObject({ refKey: 'ENTITY#shared', status: 'started' });
    // The asset sharing the id is untouched.
    expect(next.subjects[0]?.status).toBe('pending');
    expect(next.counts).toEqual({ pending: 1, started: 2, failedStart: 0 });
  });

  it("matches a run's first frame (a new executionId) to its asset's pending rows only", () => {
    const next = applyStatusToCache(base, {
      type: 'execution.status',
      assetId: 'shared',
      executionId: 'exec-asset',
      status: 'running',
    });
    expect(next.subjects[0]).toMatchObject({
      refKey: 'ASSET#shared',
      status: 'started',
      executionId: 'exec-asset',
    });
    // Never an entity sharing the id, never a row that already started.
    expect(next.subjects[1]?.status).toBe('pending');
    expect(next.subjects[2]?.executionId).toBe('exec-seg');
  });

  it('marks failed starts and recounts', () => {
    const next = applyStatusToCache(base, {
      type: 'execution.status',
      executionId: 'exec-entity',
      status: 'failed_start',
    });
    expect(next.subjects[1]?.status).toBe('failed_start');
    expect(next.counts).toEqual({ pending: 1, started: 1, failedStart: 1 });
  });

  it('ignores frames with no identifier', () => {
    expect(applyStatusToCache(base, { type: 'execution.status', status: 'running' })).toBe(base);
  });
});
