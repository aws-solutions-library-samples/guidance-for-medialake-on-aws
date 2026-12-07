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

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('@/shared/utils', () => ({ formatDateTime: (s: string) => s }));

const { inspectorMock, mediaModalMock, playbackMock } = vi.hoisted(() => ({
  inspectorMock: vi.fn(),
  mediaModalMock: vi.fn(),
  playbackMock: vi.fn(),
}));

vi.mock('@/features/pipelines', () => ({
  StatusPill: ({ status }: { status: string }) => <span data-testid="status">{status}</span>,
  StepInspector: (props: Record<string, unknown>) => {
    inspectorMock(props);
    return <div data-testid="inspector" />;
  },
  // The real implementation is unit-tested in the pipelines feature; here we only
  // care THAT the classifier is consulted rather than a kind being hardcoded.
  mediaKindFromUrl: (url?: string | null) => (url?.endsWith('.png') ? 'image' : 'other'),
}));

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
