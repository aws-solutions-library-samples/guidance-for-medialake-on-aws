/**
 * The run-group panel names each subject — a moment by its time range — with its start
 * state and a link to its run, so a failed moment can be found among many.
 */
import type { ReactNode } from 'react';
import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const live = vi.hoisted(() => ({ runGroup: null as unknown }));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, ...props }: { children: ReactNode } & Record<string, unknown>) => (
    <a
      href={`/workflows/executions?executionId=${(props.search as { executionId: string }).executionId}`}
      aria-label={props['aria-label'] as string}
    >
      {children}
    </a>
  ),
}));
vi.mock('../../hooks/useRunGroupLive', () => ({
  useRunGroupLive: () => ({
    runGroup: live.runGroup,
    isLoading: false,
    isError: false,
    isLive: true,
    showPausedIndicator: false,
  }),
}));
vi.mock('../../api/runGroups', () => ({
  useRetryFailedStarts: () => ({ mutate: vi.fn(), isPending: false }),
}));
vi.mock('../../store', () => ({
  useAssetBinItems: () => [
    {
      refKey: 'ASEG#a-1#T#0000000007340000#0000000010449000',
      display: { name: 'harbour.mp4', type: 'video' },
    },
  ],
}));

import { RunGroupProgress } from '../RunGroupProgress';

const segment = {
  ref: {
    kind: 'asset_segment',
    assetId: 'a-1',
    extent: {
      kind: 'time_range',
      timeRange: { start_time: { value: 7340, rate: 1000 }, duration: { value: 3109, rate: 1000 } },
    },
  },
  refKey: 'ASEG#a-1#T#0000000007340000#0000000010449000',
  status: 'started',
  executionId: 'rg-1-abc-0',
};
const failed = {
  ref: { kind: 'asset', assetId: 'a-2' },
  refKey: 'ASSET#a-2',
  status: 'failed_start',
  errorClass: 'ConditionsNotSatisfied',
};

describe('RunGroupProgress subjects', () => {
  it('lists each subject: a moment by its range on its asset, with state and run link', () => {
    live.runGroup = {
      runGroupId: 'rg-1',
      pipelineName: 'Clip',
      totalSubjects: 2,
      subjects: [segment, failed],
      counts: { pending: 0, started: 1, failedStart: 1 },
      executionCounts: { running: 1, succeeded: 0, failed: 0, timedOut: 0, aborted: 0, cached: 0 },
    };
    render(
      <RunGroupProgress
        activeRunGroup={{ runGroupId: 'rg-1', pipelineName: 'Clip', totalSubjects: 2 } as never}
      />
    );
    const rows = within(screen.getByTestId('run-group-subjects')).getAllByRole('listitem');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('00:00:07.340 → 00:00:10.449');
    expect(rows[0]).toHaveTextContent('harbour.mp4');
    expect(rows[0]).toHaveTextContent('Started');
    expect(within(rows[0]!).getByRole('link')).toHaveAttribute(
      'href',
      '/workflows/executions?executionId=rg-1-abc-0'
    );
    expect(rows[1]).toHaveTextContent('a-2');
    expect(rows[1]).toHaveTextContent('Failed to start');
    expect(within(rows[1]!).queryByRole('link')).toBeNull();
  });
});
