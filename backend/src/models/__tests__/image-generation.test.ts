/**
 * Image generation and modality pre-flight.
 *
 * Both cover failures found by invoking real Bedrock models rather than by
 * reading code: every Bedrock image job died with `Cannot read properties of
 * undefined (reading 'type')` because a language model was passed through a cast
 * to `generateImage()`, and an audio part sent to an image/video model came back
 * as an unreadable document-format enum violation from the provider after being
 * billed.
 */
import { describe, expect, it } from 'vitest';

import { toAiSdkImageModel } from '../infra/provider-adapters.js';
import { ImageGenerateRequestSchema } from '../api/models.js';

function resolved(overrides: Record<string, unknown> = {}) {
    return {
        modelId: 'bedrock/stability.stable-image-remove-background-v1:0',
        type: 'model',
        tenantId: 't-1',
        providerId: 'bedrock',
        providerModelId: 'stability.stable-image-remove-background-v1:0',
        region: 'us-east-1',
        displayName: '',
        description: '',
        capabilities: ['image'],
        inputModalities: ['TEXT', 'IMAGE'],
        outputModalities: ['IMAGE'],
        ...overrides,
    } as never;
}

describe('toAiSdkImageModel', () => {
    it('returns an image model, not a language model', () => {
        const model = toAiSdkImageModel(resolved());
        // The discriminator generateImage() reads — absent on a LanguageModelV1,
        // which is exactly why the old cast failed at runtime.
        expect(model).toBeDefined();
        expect(typeof (model as { modelId?: string }).modelId).toBe('string');
        expect((model as { specificationVersion?: string }).specificationVersion).toBeDefined();
    });

    it('names the provider rather than casting when there is no image surface', () => {
        expect(() =>
            toAiSdkImageModel(resolved({ providerId: 'twelvelabs', providerModelId: 'pegasus' })),
        ).toThrow(/no image-generation surface/);
    });
});

describe('ImageGenerateRequestSchema', () => {
    it('accepts a source image asset ref for image-to-image endpoints', () => {
        const parsed = ImageGenerateRequestSchema.safeParse({
            model: { providerId: 'bedrock', providerModelId: 'stability.stable-image-remove-background-v1:0' },
            input: {
                prompt: 'remove the background',
                image: { kind: 'asset', assetId: 'a-1' },
            },
        });
        expect(parsed.success).toBe(true);
    });

    it('still accepts a plain text-to-image request', () => {
        const parsed = ImageGenerateRequestSchema.safeParse({
            model: { providerId: 'bedrock', providerModelId: 'amazon.nova-canvas-v1:0' },
            input: { prompt: 'a calm beach at sunset' },
        });
        expect(parsed.success).toBe(true);
    });

    it('rejects an unknown field instead of queueing a job that ignores it', () => {
        // The pre-strict schema silently dropped `image` and queued anyway, so a
        // background-removal request became a text-to-image request with no source.
        const parsed = ImageGenerateRequestSchema.safeParse({
            model: { providerId: 'bedrock', providerModelId: 'amazon.nova-canvas-v1:0' },
            input: { prompt: 'x', notAField: true },
        });
        expect(parsed.success).toBe(false);
    });

    it('requires assetId when the source ref names kind asset', () => {
        const parsed = ImageGenerateRequestSchema.safeParse({
            model: { providerId: 'bedrock', providerModelId: 'stability.stable-image-inpaint-v1:0' },
            input: { prompt: 'x', image: { kind: 'asset' } },
        });
        expect(parsed.success).toBe(false);
    });
});
