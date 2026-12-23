/**
 * The generation routes take a `prompt` reference and `media[]`
 * beside the inline `input`. The prompt is compiled at submission, its text
 * flattened into `input.prompt`, its media placed by purpose, and the job carries
 * the prompt's attribution so the ledger row written minutes later names it.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { RequestContext } from '@medialake/utilities';

const mockEnqueueJob = vi.fn();
const mockResolvePrompt = vi.fn();

vi.mock('../../application/enqueue-job.js', () => ({
    enqueueJob: (...args: unknown[]) => mockEnqueueJob(...args),
}));

vi.mock('../../infra/invocation-repository.js', () => ({
    getJob: vi.fn(),
}));

vi.mock('../../infra/prompt-resolver.js', () => ({
    resolvePrompt: (...args: unknown[]) => mockResolvePrompt(...args),
    PromptNotFoundError: class PromptNotFoundError extends Error {
        code = 'PROMPT_NOT_FOUND';
        statusCode = 400;
    },
    PromptVariableError: class PromptVariableError extends Error {
        code = 'PROMPT_VARIABLE_ERROR';
        statusCode = 400;
    },
}));

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
    },
}));

const { generateImage } = await import('../../api/routes/generate-image.js');
const { generateVideo } = await import('../../api/routes/generate-video.js');
const { generateAudio } = await import('../../api/routes/generate-audio.js');
const { compileGenerationPrompt } = await import('../../application/generation-prompt.js');

const ctx = {
    tenantId: 't-1',
    userId: 'u-1',
    correlationId: 'c-1',
    permissions: ['models:invoke'],
} as unknown as RequestContext;

function event(body: Record<string, unknown>) {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    return { body: JSON.stringify(body), headers: {}, queryStringParameters: null } as any;
}

const promptRef = { type: 'prompt_service', promptRef: { promptId: 'p-1', range: '^2' } };

function compiled(overrides: Record<string, unknown> = {}) {
    return {
        promptId: 'p-1',
        version: '2.1.0',
        draft: false,
        label: null,
        range: '^2',
        name: 'Product shot',
        slug: 'product-shot',
        promptType: 'generation',
        produces: 'image',
        ir: {
            messages: [
                {
                    role: 'user',
                    parts: [
                        { type: 'text', text: 'A studio shot of the product.' },
                        {
                            type: 'image',
                            name: 'product',
                            purpose: 'source',
                            ref: { kind: 'asset', assetId: 'asset-9' },
                        },
                        {
                            type: 'image',
                            name: 'style',
                            purpose: 'style',
                            ref: { kind: 'url', url: 'https://example.invalid/style.png' },
                        },
                    ],
                },
            ],
        },
        settings: {},
        needs: {},
        estimatedTokens: 12,
        contentDigest: 'sha256:abc',
        warnings: [],
        ...overrides,
    };
}

beforeEach(() => {
    mockEnqueueJob.mockReset();
    mockResolvePrompt.mockReset();
    mockEnqueueJob.mockResolvedValue({
        jobId: 'j-1',
        status: 'queued',
        statusUrl: '/v1/models/jobs/j-1',
        estimatedCompletionSeconds: 30,
    });
    mockResolvePrompt.mockResolvedValue(compiled());
});

describe('compileGenerationPrompt', () => {
    it('merges media[] into the prompt variables by name and places media by purpose', async () => {
        const result = await compileGenerationPrompt({
            prompt: { ...promptRef, variables: { subject: 'a lamp' } } as never,
            media: [
                { name: 'product', ref: { kind: 'asset', assetId: 'asset-9', accepts: ['source/original'] } },
                { name: 'style', ref: { kind: 'url', url: 'https://example.invalid/style.png' } },
            ],
            ctx: { tenantId: 't-1' },
        });

        const [sent] = mockResolvePrompt.mock.calls[0];
        expect(sent.variables).toEqual({
            subject: 'a lamp',
            product: { assetId: 'asset-9', accepts: 'original' },
            style: { url: 'https://example.invalid/style.png' },
        });
        expect(result.text).toBe('A studio shot of the product.');
        expect(result.media).toEqual([
            { purpose: 'source', name: 'product', mediaClass: 'image', ref: { kind: 'asset', assetId: 'asset-9' } },
            { purpose: 'style', name: 'style', mediaClass: 'image', ref: { kind: 'url', url: 'https://example.invalid/style.png' } },
        ]);
        expect(result.attribution).toMatchObject({
            promptId: 'p-1',
            promptVersion: '2.1.0',
            promptRange: '^2',
            contentDigest: 'sha256:abc',
        });
    });

    it('refuses an s3 media ref: a prompt media variable takes an asset or a URL', async () => {
        await expect(
            compileGenerationPrompt({
                prompt: { ...promptRef, variables: {} } as never,
                media: [{ name: 'product', ref: { kind: 's3', bucket: 'b', key: 'k' } }],
                ctx: { tenantId: 't-1' },
            }),
        ).rejects.toThrow(/asset reference or a URL/);
        expect(mockResolvePrompt).not.toHaveBeenCalled();
    });

    it('records a draft compile as a test run', async () => {
        mockResolvePrompt.mockResolvedValue(compiled({ version: null, draft: true }));
        const result = await compileGenerationPrompt({
            prompt: { type: 'prompt_service', promptRef: { promptId: 'p-1', draft: true }, variables: {} } as never,
            ctx: { tenantId: 't-1' },
        });
        expect(result.attribution.promptVersion).toBeNull();
        expect(result.attribution.executionSource).toBe('test');
    });
});

describe('POST /models/generate/image with a prompt reference', () => {
    it('rejects input.prompt beside a prompt reference, and neither', async () => {
        const both = await generateImage(
            event({ model: { aliasId: 'image' }, prompt: promptRef, input: { prompt: 'inline' } }),
            ctx,
            {},
        );
        expect(both.statusCode).toBe(422);
        expect(JSON.parse(both.body).error.details[0].field).toBe('input.prompt');

        const neither = await generateImage(event({ model: { aliasId: 'image' }, input: {} }), ctx, {});
        expect(neither.statusCode).toBe(422);
        expect(mockEnqueueJob).not.toHaveBeenCalled();
    });

    it('flattens the compiled prompt into input, places the source image and carries attribution', async () => {
        const response = await generateImage(
            event({
                model: { aliasId: 'image' },
                prompt: promptRef,
                media: [{ name: 'product', ref: { kind: 'asset', assetId: 'asset-9' } }],
                input: { config: { size: '1024x1024' } },
            }),
            ctx,
            {},
        );

        expect(response.statusCode).toBe(202);
        expect(mockResolvePrompt).toHaveBeenCalledWith(
            expect.objectContaining({ variables: { product: { assetId: 'asset-9' } } }),
            expect.objectContaining({ tenantId: 't-1', onBehalfOf: { userId: 'u-1', permissions: ['models:invoke'] } }),
        );
        const [args] = mockEnqueueJob.mock.calls[0];
        expect(args.requestPayload).toMatchObject({
            prompt: 'A studio shot of the product.',
            image: { kind: 'asset', assetId: 'asset-9' },
            sourceAssetIds: ['asset-9'],
            config: { size: '1024x1024' },
            promptAttribution: {
                promptId: 'p-1',
                promptVersion: '2.1.0',
                promptName: 'Product shot',
                executionSource: 'models_service',
            },
        });
        // The route compiled the prompt itself; enqueue must not compile it again.
        expect(args.prompt).toBeUndefined();
    });

    it('keeps an explicit input.image over the prompt source part', async () => {
        await generateImage(
            event({
                model: { aliasId: 'image' },
                prompt: promptRef,
                input: { image: { kind: 'url', url: 'https://example.invalid/mine.png' } },
            }),
            ctx,
            {},
        );
        const [args] = mockEnqueueJob.mock.calls[0];
        expect(args.requestPayload.image).toEqual({ kind: 'url', url: 'https://example.invalid/mine.png' });
        expect(args.requestPayload.sourceAssetIds).toEqual(['asset-9']);
    });
});

describe('POST /models/generate/video with a prompt reference', () => {
    it('uses the first_frame part, falling back to source, as the first frame', async () => {
        mockResolvePrompt.mockResolvedValue(
            compiled({
                ir: {
                    messages: [
                        {
                            role: 'user',
                            parts: [
                                { type: 'text', text: 'Pan slowly.' },
                                {
                                    type: 'image',
                                    name: 'start',
                                    purpose: 'first_frame',
                                    ref: { kind: 'asset', assetId: 'asset-3' },
                                },
                            ],
                        },
                    ],
                },
            }),
        );
        const response = await generateVideo(
            event({ model: { aliasId: 'video' }, prompt: promptRef, input: { durationSeconds: 5 } }),
            ctx,
            {},
        );
        expect(response.statusCode).toBe(202);
        const [args] = mockEnqueueJob.mock.calls[0];
        expect(args.requestPayload).toMatchObject({
            prompt: 'Pan slowly.',
            image: { kind: 'asset', assetId: 'asset-3' },
            sourceAssetIds: ['asset-3'],
            durationSeconds: 5,
            promptAttribution: { promptId: 'p-1' },
        });
    });

    it('accepts a prompt reference as the only input (no inline prompt or image)', async () => {
        const response = await generateVideo(event({ model: { aliasId: 'video' }, prompt: promptRef, input: {} }), ctx, {});
        expect(response.statusCode).toBe(202);
    });
});

describe('POST /models/generate/audio with a prompt reference', () => {
    it('flattens the compiled text into input.prompt and carries attribution', async () => {
        const response = await generateAudio(
            event({ model: { aliasId: 'tts' }, prompt: promptRef, input: { voiceId: 'narrator' } }),
            ctx,
            {},
        );
        expect(response.statusCode).toBe(202);
        const [args] = mockEnqueueJob.mock.calls[0];
        expect(args.requestPayload).toMatchObject({
            prompt: 'A studio shot of the product.',
            voiceId: 'narrator',
            promptAttribution: { promptId: 'p-1', contentDigest: 'sha256:abc' },
        });
    });
});
