/**
 * POST /embed — the TwelveLabs SaaS (Marengo 3.5) inline branch.
 *
 * This is the search-query path: a text query against a Marengo 3.5 index must be
 * embedded by Marengo 3.5, through the tenant's TwelveLabs credential. Pinned: the
 * credential is resolved from the provider's credentialRef, the vector and token
 * count reach the response, a missing credential is a 422, and a TwelveLabs refusal
 * keeps its own status instead of becoming a 500.
 *
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';

const resolveModelReference = vi.fn();
const resolveKeyedProviderCredentials = vi.fn();
const embedSyncWithTwelveLabs = vi.fn();
const embedMany = vi.fn();

vi.mock('../../domain/catalog-resolver.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../domain/catalog-resolver.js')>()),
    resolveModelReference: (...args: unknown[]) => resolveModelReference(...args),
}));
vi.mock('../../infra/catalog-repository.js', () => ({
    getModelPolicy: vi.fn().mockResolvedValue(null),
}));
vi.mock('../../application/provider-credentials.js', () => ({
    resolveKeyedProviderCredentials: (...args: unknown[]) => resolveKeyedProviderCredentials(...args),
}));
vi.mock('../../infra/twelvelabs-embed.js', () => ({
    embedSyncWithTwelveLabs: (...args: unknown[]) => embedSyncWithTwelveLabs(...args),
}));
vi.mock('../../infra/invocation-repository.js', () => ({
    writeInvocationRecord: vi.fn().mockResolvedValue(undefined),
}));
vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: vi.fn().mockResolvedValue(undefined),
}));
vi.mock('ai', async (importOriginal) => ({
    ...(await importOriginal<typeof import('ai')>()),
    embedMany: (...args: unknown[]) => embedMany(...args),
}));

const { embed, TWELVELABS_SYNC_EMBED_CONCURRENCY } = await import('../../api/routes/embed.js');
const { MissingCredentialsError } = await import('../../application/errors.js');
const { TwelveLabsApiError } = await import('../../infra/twelvelabs-client.js');

const ctx = { tenantId: 't-1', userId: 'u-1', correlationId: 'c-1' } as RequestContext;

function event(body: unknown): APIGatewayProxyEvent {
    return {
        httpMethod: 'POST',
        path: '/v1/models/embed',
        body: JSON.stringify(body),
        headers: {},
        multiValueHeaders: {},
        isBase64Encoded: false,
        pathParameters: null,
        queryStringParameters: null,
        multiValueQueryStringParameters: null,
        stageVariables: null,
        requestContext: {} as APIGatewayProxyEvent['requestContext'],
        resource: '',
    };
}

const REQUEST = {
    model: { providerId: 'twelvelabs', providerModelId: 'marengo3.5' },
    async: false,
    input: { items: [{ id: 'query', modality: 'text', content: { text: 'anchor at a desk' } }] },
};

beforeEach(() => {
    vi.clearAllMocks();
    resolveModelReference.mockResolvedValue({
        modelId: 'twelvelabs/marengo3.5',
        providerId: 'twelvelabs',
        providerModelId: 'marengo3.5',
        region: 'us-east-1',
        status: 'active',
        capabilities: ['embed'],
        inputModalities: ['text', 'image', 'video', 'audio'],
        outputModalities: ['embedding'],
        metadata: { family: 'marengo-3.5' },
        source: { kind: 'direct' },
    });
    resolveKeyedProviderCredentials.mockResolvedValue({ apiKey: 'tl-key' });
});

describe('POST /embed — TwelveLabs Marengo 3.5 inline', () => {
    it('embeds a text query with the tenant credential and returns the vector', async () => {
        embedSyncWithTwelveLabs.mockResolvedValue({ vector: [0.1, 0.2, 0.3], inputTokens: 27, raw: {} });

        const response = await embed(event(REQUEST), ctx, {});
        expect(response.statusCode).toBe(200);

        expect(resolveKeyedProviderCredentials).toHaveBeenCalledWith('t-1', 'twelvelabs');
        expect(embedSyncWithTwelveLabs).toHaveBeenCalledWith(
            expect.objectContaining({ credentials: { apiKey: 'tl-key' }, providerModelId: 'marengo3.5' }),
        );
        // Never the AI SDK: TwelveLabs has no AI SDK embedding model.
        expect(embedMany).not.toHaveBeenCalled();

        const body = JSON.parse(response.body);
        const data = body.data ?? body;
        expect(data.embeddings[0].embedding ?? data.embeddings[0].vector).toEqual([0.1, 0.2, 0.3]);
        expect(data.dimension).toBe(3);
    });

    it('answers 422 when the tenant has no TwelveLabs credential', async () => {
        resolveKeyedProviderCredentials.mockRejectedValue(new MissingCredentialsError('twelvelabs'));
        const response = await embed(event(REQUEST), ctx, {});
        expect(response.statusCode).toBe(422);
        expect(embedSyncWithTwelveLabs).not.toHaveBeenCalled();
    });

    it('keeps a TwelveLabs refusal as its own status rather than a 500', async () => {
        embedSyncWithTwelveLabs.mockRejectedValue(
            new TwelveLabsApiError('TwelveLabs embed returned 429', { statusCode: 503, retryable: true }),
        );
        const response = await embed(event(REQUEST), ctx, {});
        expect(response.statusCode).toBe(503);
    });

    it('bounds in-flight TwelveLabs calls and keeps vectors in item order', async () => {
        let inFlight = 0;
        let peak = 0;
        embedSyncWithTwelveLabs.mockImplementation(async ({ item }: { item: { id: string } }) => {
            inFlight += 1;
            peak = Math.max(peak, inFlight);
            await new Promise((resolve) => setTimeout(resolve, 5));
            inFlight -= 1;
            return { vector: [Number(item.id)], inputTokens: 1, raw: {} };
        });
        const items = Array.from({ length: 10 }, (_, i) => ({
            id: String(i),
            modality: 'text',
            content: { text: `query ${i}` },
        }));

        const response = await embed(event({ ...REQUEST, input: { items } }), ctx, {});
        expect(response.statusCode).toBe(200);
        expect(embedSyncWithTwelveLabs).toHaveBeenCalledTimes(10);
        expect(peak).toBeLessThanOrEqual(TWELVELABS_SYNC_EMBED_CONCURRENCY);
        const body = JSON.parse(response.body);
        const data = body.data ?? body;
        expect(data.embeddings.map((e: { embedding?: number[]; vector?: number[] }) => (e.embedding ?? e.vector)?.[0])).toEqual(
            [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        );
    });

    it('is not held to the native Bedrock text cap; its own bound already applies', async () => {
        const { NATIVE_TEXT_EMBED_MAX_ITEMS } = await import('../../domain/embed-routing.js');
        embedSyncWithTwelveLabs.mockResolvedValue({ vector: [1], inputTokens: 1, raw: {} });
        const items = Array.from({ length: NATIVE_TEXT_EMBED_MAX_ITEMS + 1 }, (_, i) => ({
            id: String(i),
            modality: 'text',
            content: { text: `query ${i}` },
        }));

        const response = await embed(event({ ...REQUEST, input: { items } }), ctx, {});

        expect(response.statusCode).toBe(200);
        expect(embedSyncWithTwelveLabs).toHaveBeenCalledTimes(NATIVE_TEXT_EMBED_MAX_ITEMS + 1);
    });
});
