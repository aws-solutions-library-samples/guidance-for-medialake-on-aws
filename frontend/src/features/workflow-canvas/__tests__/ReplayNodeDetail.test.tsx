/**
 * ReplayNodeDetail — Unit Tests.
 *
 * Two claims worth pinning:
 *
 * 1. The canvas drawer hosts the SAME StepInspector the execution-detail
 *    timeline renders — one implementation of "show me this step", so the two
 *    surfaces cannot drift.
 * 2. It only mounts that inspector for a node that ACTUALLY RAN. A node with no
 *    step row has no log group and no documents; offering a panel there would put
 *    a 404 behind a button.
 *
 * Plus: the asset preview must not assert a media kind it does not know.
 */

import type React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('@/shared/utils', () => ({
  formatDateTime: (s: string) => s,
  formatElapsed: (ms?: number) => (ms == null ? '' : `${ms}ms`),
}));

const { inspectorMock, mediaModalMock, playbackMock } = vi.hoisted(() => ({
  inspectorMock: vi.fn(),
  mediaModalMock: vi.fn(),
  playbackMock: vi.fn(),
}));

vi.mock('@/features/pipelines', () => ({
  StatusPill: ({ status }: { status: string }) => <span data-testid="status">{status}</span>,
  StepErrorDisplay: () => <div data-testid="step-error" />,
  // The real picker is a select; here it is one button that picks the FIRST
  // attempt, which is all these tests need to drive the panel.
  AttemptPicker: (props: {
    attempts?: Array<{ attempt: number }>;
    onChange: (attempt: number) => void;
  }) =>
    props.attempts && props.attempts.length > 1 ? (
      <button
        type="button"
        data-testid="pick-first-attempt"
        onClick={() => props.onChange(props.attempts![0].attempt)}
      />
    ) : null,
  StepInspector: (props: Record<string, unknown>) => {
    inspectorMock(props);
    // The real inspector shows its overview as a tab; here it is simply rendered.
    return <div data-testid="inspector">{props.overview as React.ReactNode}</div>;
  },
  // The real implementation is unit-tested in the pipelines feature; here we only
  // care THAT the classifier is consulted rather than a kind being hardcoded.
  mediaKindFromUrl: (url?: string | null) => (url?.endsWith('.png') ? 'image' : 'other'),
}));

// Titles are looked up over the network; the list's own tests cover that.
vi.mock('@/features/entities/api/assetTitles', () => ({ useAssetTitles: () => ({}) }));

vi.mock('@/features/asset-detail/api/playback', () => ({
  useAssetPlaybackUrl: (assetId: string) => playbackMock(assetId),
}));

vi.mock('@/features/pipelines/components/MediaPreviewModal', () => ({
  MediaPreviewModal: (props: Record<string, unknown>) => {
    mediaModalMock(props);
    return <div data-testid="media-modal" />;
  },
}));

import { ReplayNodeDetail, type ReplayNodeDetailData } from '../components/ReplayNodeDetail';

function detail(overrides: Partial<ReplayNodeDetailData> = {}): ReplayNodeDetailData {
  return {
    label: 'Transcode',
    typeVersion: 'transcode-video@1.2.0',
    status: 'succeeded',
    startTime: '2026-07-28T00:00:00Z',
    durationLabel: '4.2s',
    assetIds: [],
    pipelineId: 'p1',
    executionId: 'e1',
    stepName: 'transcode',
    attempt: 0,
    ...overrides,
  };
}

describe('ReplayNodeDetail', () => {
  beforeEach(() => {
    inspectorMock.mockReset();
    mediaModalMock.mockReset();
    playbackMock.mockReset();
    playbackMock.mockReturnValue({ data: undefined, isLoading: false });
  });

  it('renders the shared inspector for a step that ran', () => {
    render(<ReplayNodeDetail detail={detail()} onClose={() => {}} />);

    expect(screen.getByTestId('inspector')).toBeInTheDocument();
    expect(inspectorMock).toHaveBeenCalledWith(
      expect.objectContaining({
        pipelineId: 'p1',
        executionId: 'e1',
        step: expect.objectContaining({ stepName: 'transcode', attempt: 0 }),
      })
    );
  });

  it('hands the timing and assets to the inspector as its Overview tab', () => {
    render(<ReplayNodeDetail detail={detail({ assetIds: ['asset-9'] })} onClose={() => {}} />);
    const props = inspectorMock.mock.calls[inspectorMock.mock.calls.length - 1][0];
    expect(props.overview).toBeTruthy();
    // They are inside the inspector, not stacked above it.
    expect(screen.getByTestId('inspector')).toContainElement(
      screen.getByTestId('replay-node-overview')
    );
    expect(screen.getByTestId('replay-node-assets')).toHaveTextContent('1');
  });

  it('shows the overview inline for a node that never ran, so its timing is not lost', () => {
    render(
      <ReplayNodeDetail
        detail={detail({ pipelineId: undefined, executionId: undefined, stepName: undefined })}
        onClose={() => {}}
      />
    );
    expect(screen.queryByTestId('inspector')).not.toBeInTheDocument();
    expect(screen.getByTestId('replay-node-overview')).toBeInTheDocument();
  });

  it('omits the inspector for a node that never ran', () => {
    render(
      <ReplayNodeDetail
        detail={detail({ pipelineId: undefined, executionId: undefined, stepName: undefined })}
        onClose={() => {}}
      />
    );
    expect(screen.queryByTestId('inspector')).not.toBeInTheDocument();
  });

  it('still shows identity and timing for a node that never ran', () => {
    render(
      <ReplayNodeDetail
        detail={detail({ stepName: undefined, status: undefined })}
        onClose={() => {}}
      />
    );
    expect(screen.getByText('transcode-video@1.2.0')).toBeInTheDocument();
  });

  it('forwards the deep-linked tab', () => {
    render(<ReplayNodeDetail detail={detail()} onClose={() => {}} defaultTab="logs" />);
    expect(inspectorMock).toHaveBeenCalledWith(expect.objectContaining({ defaultTab: 'logs' }));
  });

  it('opens a failed step on its logs, with the error summary above', () => {
    render(
      <ReplayNodeDetail
        detail={detail({
          status: 'failed',
          step: { stepName: 'transcode', attempt: 0, status: 'failed' } as never,
        })}
        onClose={() => {}}
      />
    );
    expect(screen.getByTestId('step-error')).toBeInTheDocument();
    expect(inspectorMock).toHaveBeenCalledWith(expect.objectContaining({ defaultTab: 'logs' }));
  });

  it('does not put an error summary on a step that succeeded', () => {
    render(<ReplayNodeDetail detail={detail()} onClose={() => {}} />);
    expect(screen.queryByTestId('step-error')).not.toBeInTheDocument();
    expect(inspectorMock).toHaveBeenCalledWith(expect.objectContaining({ defaultTab: undefined }));
  });

  it('says a stopped step did not fail, and names the step that did', () => {
    render(
      <ReplayNodeDetail
        detail={detail({ status: 'aborted', stoppedBy: 'Extract Frames' })}
        onClose={() => {}}
      />
    );
    const note = screen.getByTestId('replay-node-stopped');
    // The i18n mock returns keys, so the interpolated name is not in the text;
    // which sentence was chosen is what shows the name was known.
    expect(note).toHaveTextContent('CANVAS.EXECUTION.STOPPED_BY');
    expect(screen.queryByTestId('step-error')).not.toBeInTheDocument();
  });

  it('still says a stopped step did not fail when the failing step is unknown', () => {
    render(<ReplayNodeDetail detail={detail({ status: 'aborted' })} onClose={() => {}} />);
    expect(screen.getByTestId('replay-node-stopped')).toHaveTextContent(
      'CANVAS.EXECUTION.STOPPED_HINT'
    );
  });

  it('is not modal: nothing dims the canvas and it closes from its own button', async () => {
    const onClose = vi.fn();
    render(<ReplayNodeDetail detail={detail()} onClose={onClose} />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    await userEvent.click(screen.getByTestId('replay-node-close'));
    expect(onClose).toHaveBeenCalled();
  });

  it('closes on Escape and keeps the key from the app layout', async () => {
    // The layout listens for Escape on `document` to fold its side menus away.
    // With the panel open that is what the key did, and the panel stayed.
    const onClose = vi.fn();
    const layoutEscape = vi.fn();
    document.addEventListener('keydown', layoutEscape);
    try {
      render(<ReplayNodeDetail detail={detail()} onClose={onClose} />);
      await userEvent.keyboard('{Escape}');
      expect(onClose).toHaveBeenCalledTimes(1);
      expect(layoutEscape).not.toHaveBeenCalled();
    } finally {
      document.removeEventListener('keydown', layoutEscape);
    }
  });

  it('leaves Escape to an open dialog, and to the layout when no step is open', async () => {
    const onClose = vi.fn();
    const layoutEscape = vi.fn();
    document.addEventListener('keydown', layoutEscape);
    const dialog = document.createElement('div');
    dialog.setAttribute('role', 'dialog');
    document.body.appendChild(dialog);
    try {
      const { rerender } = render(<ReplayNodeDetail detail={detail()} onClose={onClose} />);
      // Something modal is open over the panel: the key is that thing's to handle.
      await userEvent.keyboard('{Escape}');
      expect(onClose).not.toHaveBeenCalled();
      expect(layoutEscape).toHaveBeenCalledTimes(1);

      // No panel: nothing here listens at all.
      dialog.remove();
      rerender(<ReplayNodeDetail detail={null} onClose={onClose} />);
      await userEvent.keyboard('{Escape}');
      expect(onClose).not.toHaveBeenCalled();
      expect(layoutEscape).toHaveBeenCalledTimes(2);
    } finally {
      dialog.remove();
      document.removeEventListener('keydown', layoutEscape);
    }
  });

  it('says which branch a conditional step took, and nothing for any other step', () => {
    const { rerender } = render(
      <ReplayNodeDetail detail={detail({ branchTaken: 'Needs a mezzanine' })} onClose={() => {}} />
    );
    expect(screen.getByTestId('replay-node-branch-taken')).toHaveTextContent('Needs a mezzanine');

    rerender(<ReplayNodeDetail detail={detail()} onClose={() => {}} />);
    expect(screen.queryByTestId('replay-node-branch-taken')).not.toBeInTheDocument();
  });

  it('keeps the tab the reader chose when the next node opens', async () => {
    const { rerender } = render(<ReplayNodeDetail detail={detail()} onClose={() => {}} />);
    // The (mocked) inspector reports a tab change through the prop it was given.
    const props = inspectorMock.mock.calls[inspectorMock.mock.calls.length - 1][0] as {
      onTabChange: (id: string) => void;
    };
    props.onTabChange('logs');

    rerender(
      <ReplayNodeDetail detail={detail({ stepName: 'next', label: 'Next' })} onClose={() => {}} />
    );
    expect(inspectorMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        defaultTab: 'logs',
        step: expect.objectContaining({ stepName: 'next' }),
      })
    );
  });

  describe('a step that was re-driven', () => {
    const redriven = () =>
      detail({
        status: 'succeeded',
        attempt: 1,
        attemptCount: 2,
        step: {
          stepName: 'transcode',
          attempt: 1,
          status: 'succeeded',
          attempts: [
            { stepName: 'transcode', attempt: 0, status: 'failed', durationMs: 2000 },
            { stepName: 'transcode', attempt: 1, status: 'succeeded', durationMs: 4200 },
          ],
        } as never,
      });

    it('shows the latest attempt first', () => {
      render(<ReplayNodeDetail detail={redriven()} onClose={() => {}} />);
      expect(screen.getByTestId('status')).toHaveTextContent('succeeded');
      expect(inspectorMock).toHaveBeenLastCalledWith(
        expect.objectContaining({ step: expect.objectContaining({ attempt: 1 }) })
      );
    });

    it('shows an earlier attempt with its own outcome, evidence and error', async () => {
      render(<ReplayNodeDetail detail={redriven()} onClose={() => {}} />);
      await userEvent.click(screen.getByTestId('pick-first-attempt'));

      expect(screen.getByTestId('status')).toHaveTextContent('failed');
      expect(screen.getByText('2000ms')).toBeInTheDocument();
      expect(screen.getByTestId('step-error')).toBeInTheDocument();
      expect(inspectorMock).toHaveBeenLastCalledWith(
        expect.objectContaining({
          step: expect.objectContaining({ attempt: 0, status: 'failed' }),
        })
      );
    });

    it('goes back to the latest attempt when another node opens', async () => {
      const { rerender } = render(<ReplayNodeDetail detail={redriven()} onClose={() => {}} />);
      await userEvent.click(screen.getByTestId('pick-first-attempt'));

      rerender(
        <ReplayNodeDetail detail={detail({ stepName: 'next', attempt: 0 })} onClose={() => {}} />
      );
      expect(screen.getByTestId('status')).toHaveTextContent('succeeded');
    });
  });

  it('passes the way to another step through to the inspector', () => {
    const onSelectStep = vi.fn();
    render(<ReplayNodeDetail detail={detail()} onClose={() => {}} onSelectStep={onSelectStep} />);
    expect(inspectorMock).toHaveBeenLastCalledWith(expect.objectContaining({ onSelectStep }));
  });

  it('renders nothing when no node is selected', () => {
    render(<ReplayNodeDetail detail={null} onClose={() => {}} />);
    expect(screen.queryByTestId('replay-node-detail')).not.toBeInTheDocument();
  });

  it('classifies the asset preview instead of asserting video', async () => {
    playbackMock.mockReturnValue({ data: 'https://cdn/x/frame.png', isLoading: false });
    render(<ReplayNodeDetail detail={detail({ assetIds: ['asset-1'] })} onClose={() => {}} />);

    await userEvent.click(screen.getByText('asset-1'));

    expect(mediaModalMock).toHaveBeenCalledWith(
      expect.objectContaining({ media: expect.objectContaining({ kind: 'image' }) })
    );
  });

  it('falls back to "other" when the URL says nothing about the type', async () => {
    playbackMock.mockReturnValue({ data: 'https://cdn/x/blob', isLoading: false });
    render(<ReplayNodeDetail detail={detail({ assetIds: ['asset-2'] })} onClose={() => {}} />);

    await userEvent.click(screen.getByText('asset-2'));

    expect(mediaModalMock).toHaveBeenCalledWith(
      expect.objectContaining({ media: expect.objectContaining({ kind: 'other' }) })
    );
  });
});
