/**
 * UpscalePanel — submit, poll and render an upscale job.
 *
 * The real hooks run against a mocked `api`, so the request body and the poll are
 * exercised as the service receives them.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const { mockGet, mockPost } = vi.hoisted(() => ({ mockGet: vi.fn(), mockPost: vi.fn() }));

vi.mock('@/shared/api', async (importActual) => {
  const actual = await importActual<typeof import('@/shared/api')>();
  return { ...actual, api: { get: mockGet, post: mockPost, patch: vi.fn(), delete: vi.fn() } };
});
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger');
vi.mock('@/features/search/api', () => ({ useContentSearch: () => ({ data: undefined }) }));
vi.mock('@/features/chat/runtime/GeneratedMediaSaveRow', () => ({
  GeneratedMediaSaveRow: (props: { media: { jobId?: string }; sourceAssetIds?: string[] }) => (
    <div data-testid="save-row">{`${props.media.jobId}|${props.sourceAssetIds?.join(',')}`}</div>
  ),
}));

import { UpscalePanel } from '../components/UpscalePanel';

const model = { providerId: 'huggingface', providerModelId: 'seedvr2-3b', region: 'us-east-1' };

function renderPanel(
  asset: { id: string; name: string; type: 'image' | 'video' } = {
    id: 'asset-1',
    name: 'clip.mp4',
    type: 'video',
  }
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <UpscalePanel model={model} fixedAsset={asset} />
    </QueryClientProvider>
  );
}

const run = () =>
  userEvent.click(screen.getByRole('button', { name: /AI_MODELS.TEST.UPSCALE.RUN/ }));

describe('UpscalePanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockPost.mockResolvedValue({ data: { jobId: 'job-1', status: 'queued' } });
  });

  it('submits the asset by reference with the chosen scale', async () => {
    mockGet.mockResolvedValue({ data: { jobId: 'job-1', status: 'queued' } });
    renderPanel();
    await run();

    await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
    expect(mockPost).toHaveBeenCalledWith('models/upscale', {
      model: { providerId: 'huggingface', providerModelId: 'seedvr2-3b', region: 'us-east-1' },
      input: {
        task: 'video-upscale',
        video: { kind: 'asset', assetId: 'asset-1' },
        options: { scale: 2, colorFix: 'wavelet' },
      },
    });
    expect(await screen.findByText('AI_MODELS.TEST.UPSCALE.QUEUED')).toBeInTheDocument();
    expect(mockGet).toHaveBeenCalledWith('models/jobs/job-1');
  });

  it('sends an image asset as an image-upscale task', async () => {
    mockGet.mockResolvedValue({ data: { jobId: 'job-1', status: 'processing' } });
    renderPanel({ id: 'img-1', name: 'photo.png', type: 'image' });
    await run();

    await waitFor(() => expect(mockPost).toHaveBeenCalled());
    expect(mockPost.mock.calls[0][1].input).toMatchObject({
      task: 'image-upscale',
      image: { kind: 'asset', assetId: 'img-1' },
    });
    expect(mockPost.mock.calls[0][1].input.video).toBeUndefined();
    expect(await screen.findByText('AI_MODELS.TEST.UPSCALE.PROCESSING')).toBeInTheDocument();
  });

  it('renders the video result with size, frames, duration and cost, and offers the save', async () => {
    mockGet.mockResolvedValue({
      data: {
        jobId: 'job-1',
        status: 'succeeded',
        mediaOutputs: [
          {
            url: 'https://example.test/out.mp4',
            s3Key: 'k/upscaled-0.mp4',
            contentType: 'video/mp4',
            width: 1920,
            height: 1080,
            frames: 120,
            durationSeconds: 5,
            sizeBytes: 2 * 1024 * 1024,
          },
        ],
        cost: { totalCost: 0.1234, currency: 'USD' },
        usage: { computeSeconds: 300 },
      },
    });
    renderPanel();
    await run();

    const video = await screen.findByTestId('upscale-result-video');
    expect(video).toHaveAttribute('src', 'https://example.test/out.mp4');
    expect(screen.getByText('1920×1080')).toBeInTheDocument();
    expect(screen.getByText('2 MB')).toBeInTheDocument();
    expect(screen.getByText('AI_MODELS.TEST.UPSCALE.FRAMES')).toBeInTheDocument();
    expect(screen.getByText('5s')).toBeInTheDocument();
    expect(screen.getByText('$0.1234')).toBeInTheDocument();
    expect(screen.getByTestId('save-row')).toHaveTextContent('job-1|asset-1');
  });

  it('says so when the output is an image and the model is not priced', async () => {
    mockGet.mockResolvedValue({
      data: {
        jobId: 'job-1',
        status: 'succeeded',
        mediaOutputs: [
          { url: 'https://example.test/o.png', contentType: 'image/png', width: 64, height: 64 },
        ],
        cost: { totalCost: null, currency: 'USD', reason: 'PRICING_UNAVAILABLE' },
      },
    });
    renderPanel({ id: 'img-1', name: 'photo.png', type: 'image' });
    await run();

    expect(await screen.findByTestId('upscale-result-image')).toBeInTheDocument();
    expect(screen.getByText('AI_MODELS.TEST.UPSCALE.COST_UNKNOWN')).toBeInTheDocument();
  });

  it('shows the job error code and message when the job fails', async () => {
    mockGet.mockResolvedValue({
      data: {
        jobId: 'job-1',
        status: 'failed',
        result: {
          error: { code: 'RUNTIME_UPSCALE_FAILED', message: 'The endpoint rejected the clip' },
        },
      },
    });
    renderPanel();
    await run();

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('RUNTIME_UPSCALE_FAILED');
    expect(alert).toHaveTextContent('The endpoint rejected the clip');
    expect(screen.queryByTestId('save-row')).toBeNull();
  });

  it('shows the error when the request is refused before a job exists', async () => {
    mockPost.mockRejectedValue(new Error('Model does not declare upscale'));
    renderPanel();
    await run();

    expect(await screen.findByRole('alert')).toHaveTextContent('Model does not declare upscale');
    expect(mockGet).not.toHaveBeenCalled();
  });
});
