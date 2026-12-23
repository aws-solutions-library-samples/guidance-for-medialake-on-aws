/**
 * The worker-side prompt translation: settings and media mapped at dequeue, assets
 * resolved with the worker's role, an unresolvable asset dropped and named rather
 * than failing the job.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockResolveAssetUrl = vi.fn();
vi.mock('../../infra/asset-resolver.js', () => ({
    resolveAssetUrl: (...args: unknown[]) => mockResolveAssetUrl(...args),
}));
vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
    },
}));

const { translatePromptForProvider } = await import('../../workers/async-job-worker/prompt-translation.js');

function payload(requestPayload: Record<string, unknown>, provider = 'fal') {
    return {
        tenantId: 't-1',
        jobId: 'j-1',
        provider,
        providerModelId: 'm',
        region: 'us-east-1',
        logicalModelId: 'm',
        invocationType: 'video_generation',
        userId: 'u-1',
        requestPayload,
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
    } as any;
}

beforeEach(() => {
    mockResolveAssetUrl.mockReset();
});

describe('translatePromptForProvider', () => {
    it('returns the payload untouched when the job carries no prompt', async () => {
        const p = payload({ prompt: 'x' });
        const out = await translatePromptForProvider(p, 'video');
        expect(out.payload).toBe(p);
        expect(out.droppedSettings).toEqual([]);
        expect(out.droppedMedia).toEqual([]);
    });

    it('maps settings and media for the provider, resolving asset refs with the worker role', async () => {
        mockResolveAssetUrl.mockResolvedValue('https://signed/end.png');
        const out = await translatePromptForProvider(
            payload({
                prompt: 'A chase.',
                image: { kind: 'asset', assetId: 'a-start' },
                promptSettings: { negativePrompt: 'blurry', duration: 10, count: 2 },
                promptMedia: [
                    { purpose: 'first_frame', name: 'start', mediaClass: 'image', ref: { kind: 'asset', assetId: 'a-start' } },
                    { purpose: 'last_frame', name: 'end', mediaClass: 'image', ref: { kind: 'asset', assetId: 'a-end', accepts: ['source/original'] } },
                    { purpose: 'subject', name: 'hero', mediaClass: 'image', ref: { kind: 'url', url: 'https://x/hero.png' } },
                ],
            }),
            'video',
        );
        // Only the un-placed asset is resolved; the first frame was placed by the route.
        expect(mockResolveAssetUrl).toHaveBeenCalledTimes(1);
        expect(mockResolveAssetUrl).toHaveBeenCalledWith({
            assetId: 'a-end',
            mediaType: 'image',
            accepts: ['source/original'],
            tenantId: 't-1',
        });
        expect(out.payload.requestPayload).toMatchObject({
            prompt: 'A chase.',
            durationSeconds: 10,
            options: {
                negative_prompt: 'blurry',
                end_image_url: 'https://signed/end.png',
                elements: [{ frontal_image_url: 'https://x/hero.png' }],
            },
        });
        expect(out.droppedSettings).toEqual(['count']);
        expect(out.droppedMedia).toEqual([]);
    });

    it('drops and names an asset that cannot be resolved instead of failing the job', async () => {
        mockResolveAssetUrl.mockRejectedValue(new Error('404'));
        const out = await translatePromptForProvider(
            payload({
                promptMedia: [{ purpose: 'last_frame', name: 'end', mediaClass: 'image', ref: { kind: 'asset', assetId: 'gone' } }],
            }),
            'video',
        );
        expect(out.droppedMedia).toEqual(['end (last_frame): asset could not be resolved']);
        expect(out.payload.requestPayload.options).toBeUndefined();
    });
});
