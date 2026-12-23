/**
 * Generation endpoints take a Prompt Service reference and `media[]`:
 * the prompt is compiled at submission and flattened into the worker's plain `input`.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { normalizeCompileResult } from '../../domain/prompt-ir.js';
import {
    AudioGenerateRequestSchema,
    ImageGenerateRequestSchema,
    VideoGenerateRequestSchema,
} from '../../api/models.js';

const mockResolvePrompt = vi.fn();

vi.mock('../../infra/prompt-resolver.js', () => ({
    resolvePrompt: (...args: unknown[]) => mockResolvePrompt(...args),
}));

const { compileGenerationPrompt, mediaForPurpose, assetIdsOf } = await import(
    '../../application/generation-prompt.js'
);

const promptRef = { type: 'prompt_service' as const, promptRef: { promptId: 'p-1' }, variables: { subject: 'a fox' } };
const ctx = { tenantId: 't-1' };

beforeEach(() => vi.clearAllMocks());

describe('generation request schemas', () => {
    const model = { providerId: 'fal', providerModelId: 'fal-ai/flux' };

    it('accept a prompt reference in place of input.prompt', () => {
        expect(ImageGenerateRequestSchema.safeParse({ model, prompt: promptRef, input: {} }).success).toBe(true);
        expect(AudioGenerateRequestSchema.safeParse({ model, prompt: promptRef, input: {} }).success).toBe(true);
        expect(VideoGenerateRequestSchema.safeParse({ model, prompt: promptRef, input: {} }).success).toBe(true);
    });

    it('still require some text when no prompt reference is given', () => {
        expect(ImageGenerateRequestSchema.safeParse({ model, input: {} }).success).toBe(false);
        expect(AudioGenerateRequestSchema.safeParse({ model, input: {} }).success).toBe(false);
    });

    it('reject input.prompt beside a prompt reference', () => {
        const r = ImageGenerateRequestSchema.safeParse({ model, prompt: promptRef, input: { prompt: 'x' } });
        expect(r.success).toBe(false);
    });

    it('take media[] entries naming a media variable', () => {
        const r = ImageGenerateRequestSchema.safeParse({
            model,
            prompt: promptRef,
            media: [{ name: 'source', purpose: 'source', ref: { kind: 'asset', assetId: 'a-1' } }],
            input: {},
        });
        expect(r.success).toBe(true);
    });
});

describe('compileGenerationPrompt', () => {
    it('merges media[] into the variables, flattens the text and returns media by purpose', async () => {
        mockResolvePrompt.mockResolvedValue(
            normalizeCompileResult({
                promptId: 'p-1',
                version: '1.2.0',
                name: 'Portrait',
                slug: 'portrait',
                contentDigest: 'sha256:abc',
                ir: {
                    messages: [
                        {
                            role: 'user',
                            parts: [
                                { type: 'text', text: 'Paint a fox.' },
                                { type: 'image', name: 'source', purpose: 'source', ref: { kind: 'asset', assetId: 'a-1' } },
                                { type: 'image', name: 'style', purpose: 'reference', ref: { kind: 'url', url: 'https://x/s.png' } },
                            ],
                        },
                    ],
                },
            } as never),
        );

        const compiled = await compileGenerationPrompt({
            prompt: promptRef,
            media: [
                { name: 'source', purpose: 'source', ref: { kind: 'asset', assetId: 'a-1' } },
                { name: 'style', ref: { kind: 'url', url: 'https://x/s.png' } },
            ],
            ctx,
        });

        const [sentRef] = mockResolvePrompt.mock.calls[0] as [{ variables: Record<string, unknown> }];
        expect(sentRef.variables).toEqual({
            subject: 'a fox',
            source: { assetId: 'a-1' },
            style: { url: 'https://x/s.png' },
        });
        expect(compiled.text).toBe('Paint a fox.');
        expect(mediaForPurpose(compiled.media, 'source')).toEqual({ kind: 'asset', assetId: 'a-1' });
        expect(mediaForPurpose(compiled.media, 'reference')).toEqual({ kind: 'url', url: 'https://x/s.png' });
        expect(assetIdsOf(compiled.media)).toEqual(['a-1']);
        expect(compiled.attribution).toMatchObject({
            promptId: 'p-1',
            promptVersion: '1.2.0',
            promptSlug: 'portrait',
            contentDigest: 'sha256:abc',
        });
    });

    it('rejects an s3 media entry, which a prompt media variable cannot take', async () => {
        await expect(
            compileGenerationPrompt({
                prompt: promptRef,
                media: [{ name: 'source', ref: { kind: 's3', bucket: 'b', key: 'k' } }],
                ctx,
            }),
        ).rejects.toThrow(/s3 location/);
        expect(mockResolvePrompt).not.toHaveBeenCalled();
    });
});
