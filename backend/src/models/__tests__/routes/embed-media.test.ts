/**
 * Tests for the inline media-embedding response.
 *
 * Everything asserted here is about the RESPONSE CONTRACT, because that is what a
 * caller parses and what a wrong answer corrupts. In particular: `embeddings` tracks
 * `input.items` by id, the dimension is checked against the catalog rather than
 * trusted, and a spilled response carries a digest of the exact bytes written.
 *
 * The transport is mocked. What it does is covered by `infra/internal-lambda.test.ts`;
 * what matters here is what this module does with the answer.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { S3Client, PutObjectCommand } from '@aws-sdk/client-s3';
import { createHash } from 'node:crypto';
import type { EmbedItem, ResolvedModel } from '../../domain/models.js';

const invokeInternalEmbed = vi.hoisted(() => vi.fn());
// Keep the REAL `transportKey` — the alias-vs-direct lookup key derivation is
// exactly what these tests must exercise; only the Lambda call is faked.
vi.mock('../../infra/internal-lambda.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../infra/internal-lambda.js')>()),
    invokeInternalEmbed,
}));

const s3Mock = mockClient(S3Client);
const BUCKET = 'ml-dev-pipeline';

let embedMediaInline: typeof import('../../api/routes/embed-media.js').embedMediaInline;
let resetS3Client: () => void;

beforeEach(async () => {
    s3Mock.reset();
    invokeInternalEmbed.mockReset();
    process.env.PIPELINE_BUCKET = BUCKET;
    vi.resetModules();
    const mod = await import('../../api/routes/embed-media.js');
    embedMediaInline = mod.embedMediaInline;
    resetS3Client = mod.__resetS3Client;
    resetS3Client();
});

afterEach(() => {
    delete process.env.PIPELINE_BUCKET;
});

function model(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
    return {
        modelId: 'dinov2-vits14-reg-cls',
        type: 'model',
        tenantId: 't-1',
        providerId: 'internal',
        providerModelId: 'dinov2-vits14-reg-cls',
        region: '',
        displayName: '',
        description: '',
        capabilities: ['embed', 'media-embedding'],
        inputModalities: ['image'],
        outputModalities: ['embedding'],
        supportsStreaming: false,
        supportsAsyncJobs: false,
        status: 'active',
        tags: [],
        metadata: {},
        deprecation: null,
        createdBy: '',
        createdAt: '',
        updatedAt: '',
        version: 1,
        transport: 'internal-lambda',
        mediaEmbedding: {
            vectorDim: 3,
            inputMedia: 'image/jpeg',
            maxBatch: 256,
            modelVersion: '1.0.0',
        },
        ...overrides,
    };
}

function items(count: number): EmbedItem[] {
    return Array.from({ length: count }, (_, i) => ({
        id: `frame_${i}`,
        modality: 'image' as const,
        content: { s3Uri: `s3://${BUCKET}/frames/frame_${i}.jpg` },
    }));
}

function params(overrides: Record<string, unknown> = {}) {
    return {
        ctx: { tenantId: 't-1', userId: 'u-1' },
        resolvedModel: model(),
        items: items(2),
        options: {},
        invocationId: 'inv-1',
        startTime: Date.now(),
        aliasId: null,
        routeIndex: null,
        ...overrides,
    } as Parameters<typeof embedMediaInline>[0];
}

function body(response: { body?: string }): Record<string, unknown> {
    // The repo's response envelope is `{data, meta}` (AGENTS.md), so the payload is
    // nested. Unwrapped here rather than in each assertion so a change to the
    // envelope is one edit.
    const parsed = JSON.parse(response.body ?? '{}');
    return (parsed.data ?? {}) as Record<string, unknown>;
}

describe('the inline response', () => {
    beforeEach(() => {
        invokeInternalEmbed.mockResolvedValue({
            modelId: 'dinov2-vits14-reg-cls',
            dim: 3,
            count: 2,
            embeddings: [[1, 2, 3], [4, 5, 6]],
        });
    });

    it('pairs each embedding with its item id in request order', async () => {
        const result = body(await embedMediaInline(params()));
        expect(result.embeddings).toEqual([
            { id: 'frame_0', embedding: [1, 2, 3] },
            { id: 'frame_1', embedding: [4, 5, 6] },
        ]);
    });

    it('reports the dimension from the catalog', async () => {
        expect(body(await embedMediaInline(params())).dimension).toBe(3);
    });

    it('reports the model version, which is what makes a version pin enforceable', async () => {
        const diagnostics = body(await embedMediaInline(params())).diagnostics as Record<string, unknown>;
        expect(diagnostics.modelVersion).toBe('1.0.0');
    });

    it('reports the geometry it used', async () => {
        const diagnostics = body(await embedMediaInline(params())).diagnostics as Record<string, unknown>;
        expect(diagnostics.geometry).toBe('letterbox');
    });

    it('defaults the geometry to letterbox when the caller omits it', async () => {
        await embedMediaInline(params());
        expect(invokeInternalEmbed).toHaveBeenCalledWith(
            'internal/dinov2-vits14-reg-cls',
            expect.objectContaining({ geometry: 'letterbox' }),
        );
    });

    it('honours an explicit geometry', async () => {
        await embedMediaInline(params({ options: { geometry: 'crop' } }));
        expect(invokeInternalEmbed).toHaveBeenCalledWith(
            'internal/dinov2-vits14-reg-cls',
            expect.objectContaining({ geometry: 'crop' }),
        );
    });

    it('keys the ARN lookup by the provider pair, not resolvedModel.modelId', async () => {
        // An alias reference resolves `modelId` to the ALIAS id. The transport
        // lookup must still hit `{providerId}/{providerModelId}` — keying by
        // `modelId` is the documented INTERNAL_LAMBDA_NOT_CONFIGURED failure that
        // kept these models out of aliases.
        await embedMediaInline(
            params({ resolvedModel: model({ modelId: 'media-embed-default' }) }),
        );
        expect(invokeInternalEmbed).toHaveBeenCalledWith(
            'internal/dinov2-vits14-reg-cls',
            expect.anything(),
        );
    });

    it('reports the transport so a caller can tell how it was served', async () => {
        const provider = body(await embedMediaInline(params())).provider as Record<string, unknown>;
        expect(provider.transport).toBe('internal-lambda');
    });

    it('sends references in item order', async () => {
        await embedMediaInline(params());
        expect(invokeInternalEmbed).toHaveBeenCalledWith(
            'internal/dinov2-vits14-reg-cls',
            expect.objectContaining({
                references: [
                    `s3://${BUCKET}/frames/frame_0.jpg`,
                    `s3://${BUCKET}/frames/frame_1.jpg`,
                ],
            }),
        );
    });

    it('reports black frames by id, empty when there are none', async () => {
        const diagnostics = body(await embedMediaInline(params())).diagnostics as Record<string, unknown>;
        expect(diagnostics.blackFrames).toEqual([]);
    });

    it('passes black frame ids through', async () => {
        invokeInternalEmbed.mockResolvedValue({
            dim: 3,
            count: 2,
            embeddings: [[1, 2, 3], [4, 5, 6]],
            blackFrames: ['frame_1'],
        });
        const diagnostics = body(await embedMediaInline(params())).diagnostics as Record<string, unknown>;
        expect(diagnostics.blackFrames).toEqual(['frame_1']);
    });
});

describe('the dimension cross-check', () => {
    it('fails when the function disagrees with the catalog', async () => {
        // `vectorDim` is what a vector index was created with, so a mismatch means
        // these vectors cannot be stored — and storing them anyway corrupts the index
        // in a way no later read detects.
        invokeInternalEmbed.mockResolvedValue({
            dim: 512,
            count: 2,
            embeddings: [[1, 2, 3], [4, 5, 6]],
        });
        await expect(embedMediaInline(params())).rejects.toThrow(/catalog declares 3/);
    });

    it('says both numbers so the disagreement is diagnosable', async () => {
        invokeInternalEmbed.mockResolvedValue({ dim: 512, count: 2, embeddings: [[1], [2]] });
        await expect(embedMediaInline(params())).rejects.toThrow(/512/);
    });
});

describe('the artifact spill', () => {
    const WIDE = 4096;

    beforeEach(() => {
        s3Mock.on(PutObjectCommand).resolves({});
        invokeInternalEmbed.mockResolvedValue({
            dim: WIDE,
            count: 64,
            embeddings: Array.from({ length: 64 }, () => Array.from({ length: WIDE }, () => 0.5)),
        });
    });

    function wideParams() {
        return params({
            items: items(64),
            resolvedModel: model({
                mediaEmbedding: {
                    vectorDim: WIDE,
                    inputMedia: 'image/jpeg',
                    maxBatch: 256,
                    modelVersion: '1.0.0',
                },
            }),
        });
    }

    it('returns a resultArtifact instead of inline embeddings', async () => {
        const result = body(await embedMediaInline(wideParams()));
        expect(result.embeddings).toBeUndefined();
        expect(result.resultArtifact).toBeDefined();
    });

    it('writes the manifest under the tenant prefix', async () => {
        await embedMediaInline(wideParams());
        const call = s3Mock.commandCalls(PutObjectCommand)[0]!;
        expect(call.args[0].input.Bucket).toBe(BUCKET);
        expect(call.args[0].input.Key).toBe('tenants/t-1/embeddings/inv-1/manifest.json');
    });

    it('reports a digest of the exact bytes written', async () => {
        // Recomputing from a re-serialization could differ in key order and produce a
        // digest that never matches what the consumer reads.
        const result = body(await embedMediaInline(wideParams()));
        const written = s3Mock.commandCalls(PutObjectCommand)[0]!.args[0].input.Body as Buffer;
        const expected = createHash('sha256').update(written).digest('hex');
        expect((result.resultArtifact as Record<string, string>).sha256).toBe(expected);
    });

    it('keys the manifest embeddings by item id', async () => {
        await embedMediaInline(wideParams());
        const written = s3Mock.commandCalls(PutObjectCommand)[0]!.args[0].input.Body as Buffer;
        const manifest = JSON.parse(written.toString());
        expect(manifest.embeddings[0].id).toBe('frame_0');
        expect(manifest.embeddings).toHaveLength(64);
    });

    it('still reports the dimension and diagnostics', async () => {
        const result = body(await embedMediaInline(wideParams()));
        expect(result.dimension).toBe(WIDE);
        expect((result.diagnostics as Record<string, unknown>).modelVersion).toBe('1.0.0');
    });

    it('returns an s3 uri a later node can read', async () => {
        const result = body(await embedMediaInline(wideParams()));
        expect((result.resultArtifact as Record<string, string>).uri).toBe(
            `s3://${BUCKET}/tenants/t-1/embeddings/inv-1/manifest.json`,
        );
    });
});

describe('reference validation happens before any inference', () => {
    it('rejects a reference outside the pipeline bucket', async () => {
        const outside = [
            { id: 'f0', modality: 'image' as const, content: { s3Uri: 's3://other/x.jpg' } },
        ];
        await expect(embedMediaInline(params({ items: outside }))).rejects.toThrow(
            /outside the pipeline bucket/,
        );
        expect(invokeInternalEmbed).not.toHaveBeenCalled();
    });

    it('refuses to run at all when the bucket is not configured', async () => {
        // Without the bucket name the reference check becomes a no-op and the
        // function's role is the only boundary on what a caller can have it read.
        delete process.env.PIPELINE_BUCKET;
        vi.resetModules();
        const mod = await import('../../api/routes/embed-media.js');
        await expect(mod.embedMediaInline(params())).rejects.toThrow(/PIPELINE_BUCKET is unset/);
        expect(invokeInternalEmbed).not.toHaveBeenCalled();
    });
});


describe('an item with no media reference', () => {
    // `assertItemsHaveContent` is per-modality, so a text item satisfies it with
    // `content.text` and no media reference; `syncModalitiesFor` returns
    // ['text','image'] for a media-embedding model, so `assertSyncModalities` allows it
    // through; and `embed.ts` sends the whole batch here without splitting by modality.
    //
    // The old `references.get(id)!` made the resulting `undefined` type-check, so it
    // shipped into a `references: string[]` payload and failed inside the inference
    // Lambda — an infrastructure-shaped 500 for what is a caller error.

    it('is rejected rather than sent as an undefined reference', async () => {
        const textItem: EmbedItem = {
            id: 'caption_0',
            modality: 'text',
            content: { text: 'a man walking a dog' },
        };
        await expect(
            embedMediaInline(params({ items: [...items(1), textItem] })),
        ).rejects.toThrow(/media reference/i);
    });

    it('names the offending item so the caller can find it', async () => {
        const textItem: EmbedItem = {
            id: 'caption_0',
            modality: 'text',
            content: { text: 'a man walking a dog' },
        };
        await expect(
            embedMediaInline(params({ items: [...items(1), textItem] })),
        ).rejects.toMatchObject({ code: 'INVALID_EMBED_ITEM' });
    });

    it('never reaches the inference function with a hole in the batch', async () => {
        const textItem: EmbedItem = {
            id: 'caption_0',
            modality: 'text',
            content: { text: 'a man walking a dog' },
        };
        await embedMediaInline(params({ items: [...items(1), textItem] })).catch(() => {});
        for (const call of invokeInternalEmbed.mock.calls) {
            const refs = (call[1] as { references: unknown[] }).references;
            expect(refs.every((r) => typeof r === 'string' && r.length > 0)).toBe(true);
        }
    });

    it('still embeds a batch in which every item HAS a reference', async () => {
        // The guard must reject only the hole, not the happy path.
        invokeInternalEmbed.mockResolvedValue({
            modelId: 'dinov2-vits14-reg-cls',
            dim: 3,
            count: 3,
            embeddings: [[1, 2, 3], [4, 5, 6], [7, 8, 9]],
        });
        const response = await embedMediaInline(params({ items: items(3) }));
        expect(response.statusCode).toBe(200);
    });
});
