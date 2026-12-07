/**
 * ExecutionDetail — Unit Tests.
 *
 * One content component, two containers: verifies the route layout is
 * two-column, the drawer layout single-column, and the read-only cold note.
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

const mockUseExecution = vi.fn();
const mockUseExecutionTimeline = vi.fn();
vi.mock('../../api/executions', () => ({
  useExecution: (id: string) => mockUseExecution(id),
  useExecutionTimeline: (id: string, live: boolean) => mockUseExecutionTimeline(id, live),
}));

// The inspector panel is stubbed so these tests assert WHERE it is rendered and
// with what identity, without pulling in the artifacts hook or the permission
// provider (both covered by their own suites).
const { panelMock } = vi.hoisted(() => ({ panelMock: vi.fn() }));
vi.mock('../StepInspectorPanel', () => ({
  StepInspectorPanel: (props: Record<string, unknown>) => {
    panelMock(props);
    const step = props.step as { stepName: string };
    return <div data-testid={`inspector-panel-${step.stepName}`} />;
  },
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (k: string) => k }),
}));
vi.mock('@/shared/utils', () => ({ formatDateTime: (s: string) => s }));
// Link needs a RouterProvider; stub it to a plain anchor for unit rendering.
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, ...props }: { children: React.ReactNode }) => <a {...props}>{children}</a>,
  // No router here: in-app links render as plain anchors.
  useRouter: () => undefined,
}));

import { ExecutionDetail } from '../ExecutionDetail';

const EXECUTION = {
  executionId: 'e1',
  pipelineName: 'My Pipeline',
  status: 'succeeded',
  startTime: '2026-07-05T00:00:00Z',
  durationSeconds: 42,
};

describe('ExecutionDetail', () => {
  beforeEach(() => {
    // Default: no steps (timeline empty) unless a test overrides.
    mockUseExecutionTimeline.mockReturnValue({ data: [], isLoading: false });
  });

  it('renders the step timeline when the execution has steps', () => {
    mockUseExecution.mockReturnValue({ data: EXECUTION, isLoading: false });
    mockUseExecutionTimeline.mockReturnValue({
      data: [
        {
          executionId: 'e1',
          stepName: 'n_media_info',
          attempt: 0,
          status: 'succeeded',
          attemptCount: 1,
          attempts: [],
        },
        {
          executionId: 'e1',
          stepName: 'transcode',
          attempt: 0,
          status: 'failed',
          attemptCount: 1,
          attempts: [],
        },
      ],
      isLoading: false,
    });
    render(<ExecutionDetail executionId="e1" />);
    expect(screen.getByText('n_media_info')).toBeInTheDocument();
    expect(screen.getByText('transcode')).toBeInTheDocument();
  });

  it('renders two-column layout on the route', () => {
    mockUseExecution.mockReturnValue({ data: EXECUTION, isLoading: false });
    render(<ExecutionDetail executionId="e1" layout="route" />);
    const root = screen.getByTestId('execution-detail');
    expect(root.getAttribute('data-layout')).toBe('route');
    expect(root.className).toContain('grid');
  });

  it('renders single-column layout in the drawer', () => {
    mockUseExecution.mockReturnValue({ data: EXECUTION, isLoading: false });
    render(<ExecutionDetail executionId="e1" layout="drawer" />);
    const root = screen.getByTestId('execution-detail');
    expect(root.getAttribute('data-layout')).toBe('drawer');
    expect(root.className).toContain('space-y-4');
    expect(root.className).not.toContain('grid');
  });

  it('shows the archived read-only note only when readOnly', () => {
    mockUseExecution.mockReturnValue({ data: EXECUTION, isLoading: false });
    const { rerender } = render(<ExecutionDetail executionId="e1" />);
    expect(screen.queryByRole('note')).toBeNull();

    rerender(<ExecutionDetail executionId="e1" readOnly />);
    expect(screen.getByRole('note')).toHaveTextContent(
      'PIPELINES.EXECUTIONS.DETAIL.ARCHIVED_READONLY'
    );
  });

  it('shows a spinner while loading', () => {
    mockUseExecution.mockReturnValue({ data: undefined, isLoading: true });
    render(<ExecutionDetail executionId="e1" />);
    expect(screen.getByRole('status', { hidden: true })).toBeInTheDocument();
  });

  // Every step is inspectable (the failed-only gate is gone)

  function twoStepTimeline() {
    mockUseExecution.mockReturnValue({
      data: { ...EXECUTION, pipelineId: 'p1' },
      isLoading: false,
    });
    mockUseExecutionTimeline.mockReturnValue({
      data: [
        {
          executionId: 'e1',
          stepName: 'n_media_info',
          attempt: 0,
          status: 'succeeded',
          attemptCount: 1,
          attempts: [],
        },
        {
          executionId: 'e1',
          stepName: 'transcode',
          attempt: 2,
          status: 'failed',
          errorType: 'States.TaskFailed',
          attemptCount: 3,
          attempts: [],
        },
      ],
      isLoading: false,
    });
  }

  beforeEach(() => {
    panelMock.mockReset();
  });

  it('offers an inspector on a SUCCEEDED step, not only on failures', () => {
    // The old surface returned null for any step that had not failed, which is
    // why "what did this step actually output" had no answer in the UI.
    twoStepTimeline();
    render(<ExecutionDetail executionId="e1" />);
    expect(screen.getByTestId('inspector-panel-n_media_info')).toBeInTheDocument();
  });

  it('offers an inspector on a FAILED step too', () => {
    twoStepTimeline();
    render(<ExecutionDetail executionId="e1" />);
    expect(screen.getByTestId('inspector-panel-transcode')).toBeInTheDocument();
  });

  it("passes the pipeline + execution identity and the step's own attempt", () => {
    twoStepTimeline();
    render(<ExecutionDetail executionId="e1" />);
    expect(panelMock).toHaveBeenCalledWith(
      expect.objectContaining({
        pipelineId: 'p1',
        executionId: 'e1',
        step: expect.objectContaining({ stepName: 'transcode', attempt: 2 }),
      })
    );
  });

  it('keeps the error summary above the inspector for a failed step', () => {
    // Error class/message is a summary of the failure, not one of the step's
    // documents — it stays visible without expanding anything.
    twoStepTimeline();
    render(<ExecutionDetail executionId="e1" />);
    expect(screen.getByTestId('step-error-display')).toBeInTheDocument();
  });

  it('opens only the deep-linked step, on the requested tab', () => {
    twoStepTimeline();
    render(<ExecutionDetail executionId="e1" stepName="transcode" tab="logs" />);

    const calls = panelMock.mock.calls.map(([props]) => props as Record<string, unknown>);
    const transcode = calls.find(
      (props) => (props.step as { stepName: string }).stepName === 'transcode'
    );
    const other = calls.find(
      (props) => (props.step as { stepName: string }).stepName === 'n_media_info'
    );
    expect(transcode).toMatchObject({ defaultOpen: true, defaultTab: 'logs' });
    expect(other).toMatchObject({ defaultOpen: false });
  });
});

describe('ExecutionDetail scoped to a host asset', () => {
  /**
   * When this drawer opens from an asset-detail run card, its "Registered in
   * catalog" section IS the produced list the reader just clicked — the same rows,
   * each stamped with the asset id they were already looking at. Scoping collapses
   * that section and drops the repeated link. The INPUT half is not duplicated on
   * that surface, which is why the section is collapsed rather than removed.
   */
  const WITH_ASSETS = {
    ...EXECUTION,
    inputSubjects: [{ assetId: 'ast-host' }],
    producedAssets: [
      { assetId: 'ast-host', kind: 'representation', representationId: 'rep-proxy' },
    ],
  };

  beforeEach(() => {
    mockUseExecutionTimeline.mockReturnValue({ data: [], isLoading: false });
    mockUseExecution.mockReturnValue({ data: WITH_ASSETS, isLoading: false });
  });

  it('collapses the assets section and hides the repeated asset link', () => {
    render(<ExecutionDetail executionId="e1" scopedAssetId="ast-host" />);

    const disclosure = screen.getByTestId('involved-assets-disclosure');
    expect(disclosure).toBeInTheDocument();
    // Closed on arrival — `open` absent, not merely falsy-styled.
    expect(disclosure).not.toHaveAttribute('open');
    // Scoped to the PRODUCED list: the input chip legitimately still links to
    // the same asset (an input chip is identity-only), so asserting across the
    // whole section could not tell the two apart.
    const producedLinks = Array.from(
      screen.getByTestId('produced-asset-list').querySelectorAll('a')
    ).map((a) => a.getAttribute('href'));
    expect(producedLinks).not.toContain('/assets/ast-host');
    // The representation deep link is untouched — that IS the row's subject.
    expect(producedLinks).toContain('/assets/ast-host?rep=rep-proxy');
  });

  it('leaves the section expanded and linked when nothing scopes it', () => {
    render(<ExecutionDetail executionId="e1" />);

    expect(screen.queryByTestId('involved-assets-disclosure')).toBeNull();
    expect(screen.getByTestId('involved-assets')).toBeInTheDocument();
    const producedLinks = Array.from(
      screen.getByTestId('produced-asset-list').querySelectorAll('a')
    ).map((a) => a.getAttribute('href'));
    expect(producedLinks).toContain('/assets/ast-host');
  });

  it('still renders the section content, one disclosure away', () => {
    render(<ExecutionDetail executionId="e1" scopedAssetId="ast-host" />);
    // Collapsed, not removed: the run's INPUTS live here and appear nowhere on
    // the asset-detail Pipelines tab.
    expect(screen.getByTestId('involved-assets')).toBeInTheDocument();
    expect(screen.getByTestId('asset-chip')).toBeInTheDocument();
  });
});
