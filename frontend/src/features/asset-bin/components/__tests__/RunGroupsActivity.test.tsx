/**
 * RunGroupsActivity — the Activity side's run list: newest first, the focused (else
 * newest) group open with the live panel, the rest collapsed, each dismissible.
 */
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key} ${JSON.stringify(opts)}` : key,
  }),
}));
vi.mock('../RunGroupProgress', () => ({
  RunGroupProgress: ({ activeRunGroup }: { activeRunGroup: { runGroupId: string } }) => (
    <div data-testid={`progress-${activeRunGroup.runGroupId}`}>live</div>
  ),
}));
vi.mock('@/config/design-system', () => ({
  Button: ({
    children,
    onPress,
    ...rest
  }: {
    children: React.ReactNode;
    onPress?: () => void;
    'aria-label'?: string;
    'data-testid'?: string;
  }) => (
    <button
      type="button"
      onClick={onPress}
      aria-label={rest['aria-label']}
      data-testid={rest['data-testid']}
    >
      {children}
    </button>
  ),
}));

import { RunGroupsActivity } from '../RunGroupsActivity';

const groups = [
  {
    runGroupId: 'rg-2',
    pipelineId: 'p',
    pipelineName: 'Social-Reframe',
    totalSubjects: 3,
    startedAt: 2,
  },
  {
    runGroupId: 'rg-1',
    pipelineId: 'p',
    pipelineName: 'Transcribe',
    totalSubjects: 1,
    startedAt: 1,
  },
];

describe('RunGroupsActivity', () => {
  it('renders nothing when there are no runs', () => {
    const { container } = render(<RunGroupsActivity runGroups={[]} onDismiss={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('opens the newest run with its live panel and keeps the others collapsed', () => {
    render(<RunGroupsActivity runGroups={groups} onDismiss={vi.fn()} />);
    expect(screen.getByText('ACTIVITY.PIPELINE_RUNS')).toBeInTheDocument();
    expect(screen.getByTestId('progress-rg-2')).toBeInTheDocument();
    expect(screen.queryByTestId('progress-rg-1')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Transcribe/, expanded: false }));
    expect(screen.getByTestId('progress-rg-1')).toBeInTheDocument();
  });

  it('opens and rings the focused run instead of the newest', () => {
    render(<RunGroupsActivity runGroups={groups} focusRunGroupId="rg-1" onDismiss={vi.fn()} />);
    expect(screen.getByTestId('progress-rg-1')).toBeInTheDocument();
    expect(screen.queryByTestId('progress-rg-2')).not.toBeInTheDocument();
    expect(screen.getByTestId('activity-run-group-rg-1').className).toContain('border-primary');
  });

  it('dismiss hands back the run group id', () => {
    const onDismiss = vi.fn();
    render(<RunGroupsActivity runGroups={groups} onDismiss={onDismiss} />);
    fireEvent.click(screen.getByTestId('activity-run-group-dismiss-rg-2'));
    expect(onDismiss).toHaveBeenCalledWith('rg-2');
  });

  it('offers older runs only when the server has more', () => {
    const onLoadMore = vi.fn();
    const { rerender } = render(
      <RunGroupsActivity runGroups={groups} onDismiss={vi.fn()} onLoadMore={onLoadMore} />
    );
    expect(screen.queryByTestId('activity-run-groups-load-more')).not.toBeInTheDocument();
    rerender(
      <RunGroupsActivity runGroups={groups} onDismiss={vi.fn()} hasMore onLoadMore={onLoadMore} />
    );
    fireEvent.click(screen.getByTestId('activity-run-groups-load-more'));
    expect(onLoadMore).toHaveBeenCalledOnce();
  });
});
