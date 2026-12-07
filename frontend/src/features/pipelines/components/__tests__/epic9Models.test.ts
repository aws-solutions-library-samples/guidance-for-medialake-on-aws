/**
 * assetHistoryModel + runsDockModel — Unit Tests.
 */

import { describe, it, expect } from 'vitest';
import {
  assetDirection,
  nowProcessing,
  history,
  isEmpty,
  newestExecutionId,
} from '../assetHistoryModel';
import {
  dockListFilters,
  dockMatchingCount,
  dockNarrowingFilters,
  dockStats,
  isListableInDock,
  runDurationSeconds,
} from '../runsDockModel';
import type { Execution, ExecutionStatus } from '../../types';

function exec(id: string, status: ExecutionStatus, startTime = ''): Execution {
  return { executionId: id, pipelineId: 'p', pipelineName: 'P', status, startTime } as Execution;
}

describe('9.2/9.3 asset history model', () => {
  it('derives asset direction from input/produced sets', () => {
    expect(assetDirection('a1', ['a1'], [])).toBe('in');
    expect(assetDirection('a2', [], ['a2'])).toBe('out');
    expect(assetDirection('a3', ['a3'], ['a3'])).toBe('both');
  });

  it('now-processing = running executions', () => {
    const rows = [exec('e1', 'running'), exec('e2', 'succeeded')];
    expect(nowProcessing(rows).map((e) => e.executionId)).toEqual(['e1']);
  });

  it('history = terminal executions newest-first', () => {
    const rows = [
      exec('old', 'succeeded', '2026-07-01T00:00:00Z'),
      exec('new', 'failed', '2026-07-05T00:00:00Z'),
      exec('live', 'running', '2026-07-06T00:00:00Z'),
    ];
    expect(history(rows).map((e) => e.executionId)).toEqual(['new', 'old']); // running excluded
  });

  it('empty state', () => {
    expect(isEmpty([])).toBe(true);
    expect(isEmpty([exec('e1', 'succeeded')])).toBe(false);
  });

  describe('newestExecutionId — which run opens expanded', () => {
    it('prefers a live run over any finished one', () => {
      // Something happening now is the reason you opened the tab, even when a
      // terminal run started more recently.
      const rows = [
        exec('done', 'succeeded', '2026-07-09T00:00:00Z'),
        exec('live', 'running', '2026-07-01T00:00:00Z'),
      ];
      expect(newestExecutionId(rows)).toBe('live');
    });

    it('falls back to the newest terminal run', () => {
      const rows = [
        exec('old', 'succeeded', '2026-07-01T00:00:00Z'),
        exec('new', 'failed', '2026-07-05T00:00:00Z'),
      ];
      expect(newestExecutionId(rows)).toBe('new');
    });

    it('is null with no runs at all', () => {
      expect(newestExecutionId([])).toBeNull();
    });
  });
});

describe('9.4/9.5 runs dock model', () => {
  const input = {
    pipelineId: 'p1',
    statuses: [] as string[],
    rangeBounds: {},
    includeTest: false,
    sortOrder: 'desc' as const,
  };

  it('narrows server-side by pipeline only when nothing else is chosen', () => {
    expect(dockNarrowingFilters(input)).toEqual({ pipeline_id: 'p1' });
  });

  it('ORs statuses, carries the resolved range and the test scope', () => {
    const out = dockNarrowingFilters({
      ...input,
      statuses: ['failed', 'timed_out'],
      rangeBounds: { startTimeAfter: '2026-07-01T00:00:00Z' },
      includeTest: true,
    });
    expect(out).toEqual({
      pipeline_id: 'p1',
      status: 'failed,timed_out',
      startTimeAfter: '2026-07-01T00:00:00Z',
      include_test: true,
    });
  });

  it('sorts on start time with a stable tie-break, and keeps sort out of the facets', () => {
    const list = dockListFilters({ ...input, sortOrder: 'asc' });
    expect(list).toMatchObject({
      sort_by: 'start_time',
      sort_order: 'asc',
      secondary_sort_by: 'execution_id',
    });
    expect(dockNarrowingFilters(input)).not.toHaveProperty('sort_by');
  });

  it('stats are unknown until the facet loads, then a missing bucket is zero', () => {
    expect(dockStats(undefined)).toEqual({ total: null, byStatus: {} });
    const stats = dockStats({
      status: {
        axis: 'status',
        truncated: false,
        values: [
          { value: 'succeeded', count: 7 },
          { value: 'failed', count: 2 },
        ],
      },
    });
    expect(stats.total).toBe(9);
    expect(stats.byStatus.failed).toBe(2);
    expect(stats.byStatus.aborted).toBe(0);
  });

  it('duration uses the stored value once terminal and wall clock while running', () => {
    expect(runDurationSeconds({ ...exec('a', 'succeeded'), durationSeconds: 42 })).toBe(42);
    const running = exec('b', 'running', '2026-07-01T00:00:00Z');
    expect(runDurationSeconds(running, Date.parse('2026-07-01T00:01:30Z'))).toBe(90);
    expect(runDurationSeconds(exec('c', 'running', 'not-a-date'))).toBeNull();
  });

  it('header count follows the status selection, not the facet total', () => {
    const stats = dockStats({
      status: {
        axis: 'status',
        truncated: false,
        values: [
          { value: 'succeeded', count: 7 },
          { value: 'failed', count: 2 },
          { value: 'aborted', count: 1 },
        ],
      },
    });
    expect(dockMatchingCount(stats, [])).toBe(10);
    expect(dockMatchingCount(stats, ['failed'])).toBe(2);
    expect(dockMatchingCount(stats, ['failed', 'aborted'])).toBe(3);
    expect(dockMatchingCount(stats, ['running'])).toBe(0);
    expect(dockMatchingCount(dockStats(undefined), ['failed'])).toBeNull();
  });

  it('cold runs are not listed in the dock', () => {
    expect(isListableInDock({ ...exec('e1', 'succeeded'), cold: true })).toBe(false);
    expect(isListableInDock(exec('e2', 'succeeded'))).toBe(true);
  });
});
