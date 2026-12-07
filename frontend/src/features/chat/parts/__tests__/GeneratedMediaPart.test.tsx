/**
 * A `media.generated` part renders the generated output and its save row.
 *
 * The part carries no URL. A keyed part reads a fresh preview URL from
 * `GET models/jobs/{jobId}` and matches its output by storage key; a keyless part
 * stands for an unfinished job and hands it to the polling card. Both pass the
 * part's own `sourceAssetIds` on, which is what the save row's provenance needs.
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
      media: { url: string; key?: string; jobId?: string };
      sourceAssetIds?: readonly string[];
    }) => (
      <div data-testid="generated">
        {media.key}|{media.url}|{media.jobId}|{(sourceAssetIds ?? []).join(',')}
      </div>
    ),
    ChatPendingMediaCard: ({
      job,
      sourceAssetIds,
    }: {
      job: { jobId: string; status: string };
      sourceAssetIds?: readonly string[];
    }) => (
      <div data-testid="pending">
        {job.jobId}|{job.status}|{(sourceAssetIds ?? []).join(',')}
      </div>
    ),
  };
});

import { GeneratedMediaPart } from '../GeneratedMediaPart';
import { GeneratedMediaIndexContext } from '../generatedMediaIndex';
import { indexGeneratedMedia } from '../generatedMediaIndex';
import { registerBuiltInParts } from '../builtInParts';
import { resolvePart } from '../partRegistry';

const generated = (payload: Record<string, unknown>, id = 'p1') => ({
  id,
  type: 'media.generated',
  version: '1.0.0',
  payload: { toolCallId: 'c1', sourceAssetIds: ['ast-1'], ...payload },
});

const JOB = {
  data: {
    jobId: 'j1',
    status: 'succeeded',
    mediaOutputs: [
      { url: 'https://b/0?X-Amz-Date=20990101T000000Z&X-Amz-Expires=900', s3Key: 'k0' },
      { url: 'https://b/1?X-Amz-Date=20990101T000000Z&X-Amz-Expires=900', s3Key: 'k1' },
    ],
  },
};

describe('GeneratedMediaPart', () => {
  beforeEach(() => get.mockReset());

  it('is the registered renderer for media.generated 1.x', () => {
    registerBuiltInParts();
    expect(resolvePart({ type: 'media.generated', version: '1.0.0' })).toBe(GeneratedMediaPart);
  });

  it('reads the preview URL from the job and keeps the part’s sources', async () => {
    get.mockResolvedValue(JOB);
    render(
      <GeneratedMediaPart
        part={generated({ jobId: 'j1', jobStatus: 'succeeded', storageKey: 'k1' })}
      />
    );
    expect(await screen.findByTestId('generated')).toHaveTextContent(
      'k1|https://b/1?X-Amz-Date=20990101T000000Z&X-Amz-Expires=900|j1|ast-1'
    );
    expect(get).toHaveBeenCalledWith('models/jobs/j1');
  });

  it('says so when the job no longer has the output', async () => {
    get.mockResolvedValue(JOB);
    render(
      <GeneratedMediaPart
        part={generated({ jobId: 'j1', jobStatus: 'succeeded', storageKey: 'gone' })}
      />
    );
    expect(await screen.findByText(/no longer available/)).toBeInTheDocument();
  });

  it('hands an unfinished job to the polling card with the part’s sources', () => {
    render(<GeneratedMediaPart part={generated({ jobId: 'j2', jobStatus: 'processing' })} />);
    expect(screen.getByTestId('pending')).toHaveTextContent('j2|processing|ast-1');
    expect(get).not.toHaveBeenCalled();
  });

  it('says a failed job failed', () => {
    render(<GeneratedMediaPart part={generated({ jobId: 'j3', jobStatus: 'failed' })} />);
    expect(screen.getByText(/generation failed/i)).toBeInTheDocument();
  });

  it('renders nothing for a duplicate and uses the latest status', async () => {
    get.mockResolvedValue(JOB);
    const index = indexGeneratedMedia([
      { id: 'p1', jobId: 'j1', jobStatus: 'processing' },
      { id: 'p2', jobId: 'j1', jobStatus: 'succeeded', storageKey: 'k0' },
      { id: 'p3', jobId: 'j1', jobStatus: 'succeeded', storageKey: 'k0' },
    ]);
    const { container } = render(
      <GeneratedMediaIndexContext.Provider value={index}>
        <GeneratedMediaPart part={generated({ jobId: 'j1', jobStatus: 'processing' }, 'p1')} />
        <GeneratedMediaPart
          part={generated({ jobId: 'j1', jobStatus: 'succeeded', storageKey: 'k0' }, 'p2')}
        />
        <GeneratedMediaPart
          part={generated({ jobId: 'j1', jobStatus: 'succeeded', storageKey: 'k0' }, 'p3')}
        />
      </GeneratedMediaIndexContext.Provider>
    );
    await waitFor(() => expect(screen.getAllByTestId('generated')).toHaveLength(1));
    expect(screen.queryByTestId('pending')).toBeNull();
    expect(container.textContent).toContain('k0|');
  });

  it('refuses a payload without a job id', () => {
    const { container } = render(<GeneratedMediaPart part={generated({ jobStatus: 'queued' })} />);
    expect(container.textContent).toBe('');
  });
});
