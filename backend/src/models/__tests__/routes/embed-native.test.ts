/**
 * POST /embed — the native Bedrock text branch (Cohere, Nova multimodal, Marengo).
 *
 * Native embedding takes one input per `InvokeModel`, so the item count is the
 * number of provider calls one request makes. Pinned: a batch over
 * `NATIVE_TEXT_EMBED_MAX_ITEMS` is refused with 413 before any call, the calls that
 * do run are bounded, and the vectors keep item order.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';

const resolveModelReference = vi.fn();
const nativeEmbedText = vi.fn();
const embedMany = vi.fn();

vi.mock('../../domain/catalog-resolver.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../domain/catalog-resolver.js')>()),
    resolveModelReference: (...args: unknown[]) => resolveModelReference(...args),
}));
vi.mock('../../infra/catalog-repository.js', () => ({
    getModelPolicy: vi.fn().mockResolvedValue(null),
}));
vi.mock('../../infra/bedrock-native.js', () => ({
    nativeEmbedText: (...args: unknown[]) => nativeEmbedText(...args),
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

const { embed, NATIVE_SYNC_EMBED_CONCURRENCY } = await import('../../api/routes/embed.js');
const { NATIVE_TEXT_EMBED_MAX_ITEMS } = await import('../../domain/embed-routing.js');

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

function textItems(count: number) {
    return Array.from({ length: count }, (_, i) => ({
        id: String(i),
        modality: 'text',
        content: { text: `passage ${i}` },
    }));
}

function request(count: number) {
    return {
        model: { providerId: 'bedrock', providerModelId: 'cohere.embed-english-v3' },
        async: false,
        input: { items: textItems(count) },
    };
}

beforeEach(() => {
    vi.clearAllMocks();
    resolveModelReference.mockResolvedValue({
        modelId: 'bedrock/cohere.embed-english-v3',
        providerId: 'bedrock',
        providerModelId: 'cohere.embed-english-v3',
        region: 'us-east-1',
        status: 'active',
        capabilities: ['embed'],
        inputModalities: ['text'],
        outputModalities: ['embedding'],
        metadata: {},
        source: { kind: 'direct' },
    });
});

describe('POST /embed — native Bedrock text', () => {
    it(`refuses more than ${NATIVE_TEXT_EMBED_MAX_ITEMS} items with 413 before any InvokeModel`, async () => {
        const response = await embed(event(request(NATIVE_TEXT_EMBED_MAX_ITEMS + 1)), ctx, {});

        expect(response.statusCode).toBe(413);
        expect(JSON.parse(response.body).error.code).toBe('BATCH_TOO_LARGE');
        expect(nativeEmbedText).not.toHaveBeenCalled();
    });

    it('accepts a batch at the cap, bounding in-flight calls and keeping item order', async () => {
        let inFlight = 0;
        let peak = 0;
        nativeEmbedText.mockImplementation(async (_model: unknown, text: string) => {
            inFlight += 1;
            peak = Math.max(peak, inFlight);
            await new Promise((resolve) => setTimeout(resolve, 1));
            inFlight -= 1;
            return { vector: [Number(text.split(' ')[1])] };
        });

        const response = await embed(event(request(NATIVE_TEXT_EMBED_MAX_ITEMS)), ctx, {});

        expect(response.statusCode).toBe(200);
        expect(nativeEmbedText).toHaveBeenCalledTimes(NATIVE_TEXT_EMBED_MAX_ITEMS);
        expect(peak).toBeLessThanOrEqual(NATIVE_SYNC_EMBED_CONCURRENCY);
        expect(embedMany).not.toHaveBeenCalled();
        const body = JSON.parse(response.body);
        const data = body.data ?? body;
        const firsts = data.embeddings.map(
            (e: { embedding?: number[]; vector?: number[] }) => (e.embedding ?? e.vector)?.[0],
        );
        expect(firsts).toEqual(Array.from({ length: NATIVE_TEXT_EMBED_MAX_ITEMS }, (_, i) => i));
    });
});
