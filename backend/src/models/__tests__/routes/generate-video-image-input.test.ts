/**
 * POST /generate/video accepts a library asset as the first frame (`input.image`)
 * so image-to-video works with providers that cannot fetch Media Lake media.
 */
import { describe, it, expect } from 'vitest';
import { VideoGenerateRequestSchema } from '../../api/models.js';

const model = { providerId: 'higgsfield', providerModelId: 'bytedance/seedance-2.5/image-to-video' };

describe('VideoGenerateRequestSchema input.image', () => {
    it('accepts an asset ref as the only input', () => {
        const r = VideoGenerateRequestSchema.safeParse({
            model,
            input: { image: { kind: 'asset', assetId: 'a-1' } },
        });
        expect(r.success).toBe(true);
    });

    it('rejects imageUrl and image together', () => {
        const r = VideoGenerateRequestSchema.safeParse({
            model,
            input: { imageUrl: 'https://x/y.jpg', image: { kind: 'asset', assetId: 'a-1' } },
        });
        expect(r.success).toBe(false);
    });

    it('still requires one of prompt, imageUrl or image', () => {
        const r = VideoGenerateRequestSchema.safeParse({ model, input: {} });
        expect(r.success).toBe(false);
    });

    it('rejects an asset ref without an assetId', () => {
        const r = VideoGenerateRequestSchema.safeParse({ model, input: { image: { kind: 'asset' } } });
        expect(r.success).toBe(false);
    });
});
