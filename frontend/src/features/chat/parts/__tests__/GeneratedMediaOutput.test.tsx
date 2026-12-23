/**
 * The generated-media output as a standalone piece: plain props, no thread, no index context.
 * The Generated tab of the Agents panel places it directly.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (_k: string, o?: { defaultValue?: string }) => o?.defaultValue ?? _k }),
}));

const get = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: { get: (...a: unknown[]) => get(...a) },
}));

vi.mock('../../runtime/ChatAssetCard', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../runtime/ChatAssetCard')>();
  return {
    ...actual,
    ChatGeneratedMediaCard: ({
      media,
      sourceAssetIds,
    }: {
      media: { key?: string; jobId?: string };
      sourceAssetIds?: readonly string[];
    }) => (
      <div data-testid="generated">
        {media.key}|{media.jobId}|{(sourceAssetIds ?? []).join(',')}
      </div>
    ),
    ChatPendingMediaCard: ({ job }: { job: { jobId: string; status: string } }) => (
      <div data-testid="pending">
        {job.jobId}|{job.status}
      </div>
    ),
  };
});

import { GeneratedMediaOutput } from '../GeneratedMediaPart';

describe('GeneratedMediaOutput', () => {
  beforeEach(() => get.mockReset());

  it('renders a stored output from its job and key, with no provider around it', async () => {
    get.mockResolvedValue({
      data: {
        jobId: 'j1',
        status: 'succeeded',
        mediaOutputs: [
          { url: 'https://b/0?X-Amz-Date=20990101T000000Z&X-Amz-Expires=900', s3Key: 'k0' },
        ],
      },
    });
    render(<GeneratedMediaOutput jobId="j1" storageKey="k0" sourceAssetIds={['ast-1']} />);
    await waitFor(() => expect(screen.getByTestId('generated').textContent).toBe('k0|j1|ast-1'));
    expect(get).toHaveBeenCalledWith('models/jobs/j1');
  });

  it('hands an unfinished job to the polling card, defaulting to processing', () => {
    render(<GeneratedMediaOutput jobId="j2" />);
    expect(screen.getByTestId('pending').textContent).toBe('j2|processing');
  });

  it('says so when the generation failed', () => {
    render(<GeneratedMediaOutput jobId="j3" jobStatus="failed" />);
    expect(screen.getByText('The generation failed.')).toBeInTheDocument();
  });
});
