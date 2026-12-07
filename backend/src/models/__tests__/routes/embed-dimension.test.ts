/**
 * POST /embed — the requested output dimension on the synchronous AI SDK text path.
 *
 * The bug: `options.dimension` never reached the provider. generate-embeddings asks
 * Titan Text Embeddings V2 for 512, the model answered at its default 1024, and
 * store-embeddings refused the batch as the wrong width for the 512-wide index.
 *
 * These run the real route and the INSTALLED Bedrock SDK with only `fetch` stubbed,
 * so they pin the body actually sent to Bedrock: the width is forwarded when the
 * model offers it, refused (422 VALIDATION_ERROR, no provider call) when it does not,
 * and absent — today's request, byte for byte — when the caller asks for none.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';

const resolveModelReference = vi.fn();

vi.mock('../../domain/catalog-resolver.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../domain/catalog-resolver.js')>()),
    resolveModelReference: (...args: unknown[]) => resolveModelReference(...args),
}));
vi.mock('../../infra/catalog-repository.js', () => ({
    getModelPolicy: vi.fn().mockResolvedValue(null),
}));
vi.mock('../../infra/invocation-repository.js', () => ({
    writeInvocationRecord: vi.fn().mockResolvedValue(undefined),
}));
vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: vi.fn().mockResolvedValue(undefined),
}));

const { embed } = await import('../../api/routes/embed.js');

const ctx = { tenantId: 't-1', userId: 'u-1', correlationId: 'c-1' } as RequestContext;

const TITAN_V2 = 'amazon.titan-embed-text-v2:0';
const TEXT = 'the harbour at first light';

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

function request(providerModelId: string, options?: Record<string, unknown>) {
    return {
        model: { providerId: 'bedrock', providerModelId },
        async: false,
        input: { items: [{ id: 'transcript', modality: 'text', content: { text: TEXT } }] },
        ...(options ? { options } : {}),
    };
}

function resolved(providerModelId: string) {
    return {
        modelId: `bedrock/${providerModelId}`,
        providerId: 'bedrock',
        providerModelId,
        region: 'us-east-1',
        status: 'active',
        capabilities: ['embed'],
        inputModalities: ['text'],
        outputModalities: ['embedding'],
        inferenceTypesSupported: ['ON_DEMAND'],
        metadata: {},
        source: { kind: 'direct' },
    };
}

/** Bedrock InvokeModel bodies the SDK sent. */
const sent: Record<string, unknown>[] = [];
const fetchMock = vi.fn(async (_input: string | URL | Request, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
    sent.push(body);
    // Titan's behaviour: the requested width, else its 1024 default.
    const width = typeof body.dimensions === 'number' ? body.dimensions : 1024;
    return new Response(
        JSON.stringify({
            embedding: Array.from({ length: width }, () => 0.01),
            inputTextTokenCount: 6,
        }),
        { status: 200, headers: { 'content-type': 'application/json' } },
    );
});

function data(response: { body: string }) {
    const parsed = JSON.parse(response.body);
    return parsed.data ?? parsed;
}

beforeEach(() => {
    vi.clearAllMocks();
    sent.length = 0;
    // The Bedrock provider signs from env credentials and captures `fetch` when the
    // route builds it, so both are stubbed before the request runs.
    vi.stubEnv('AWS_ACCESS_KEY_ID', 'AKIDEXAMPLE');
    vi.stubEnv('AWS_SECRET_ACCESS_KEY', 'test-secret');
    vi.stubGlobal('fetch', fetchMock);
    resolveModelReference.mockResolvedValue(resolved(TITAN_V2));
});

afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
});

describe('POST /embed — requested output dimension (Titan Text Embeddings V2)', () => {
    it('asks Titan for 512 when the request does, and reports the width it got', async () => {
        const response = await embed(event(request(TITAN_V2, { dimension: 512 })), ctx, {});

        expect(response.statusCode).toBe(200);
        expect(sent).toEqual([{ inputText: TEXT, dimensions: 512 }]);
        const body = data(response);
        expect(body.embeddings[0].vector).toHaveLength(512);
        // Read off the vectors, never copied from the request.
        expect(body.dimension).toBe(512);
    });

    it('refuses a width Titan does not offer, before any provider call', async () => {
        const response = await embed(event(request(TITAN_V2, { dimension: 768 })), ctx, {});

        expect(response.statusCode).toBe(422);
        const { error } = JSON.parse(response.body);
        expect(error.code).toBe('VALIDATION_ERROR');
        expect(error.message).toContain('256, 512, 1024');
        expect(error.message).toContain('options.dimension 768');
        expect(fetchMock).not.toHaveBeenCalled();
    });

    it("keeps today's request when no width is asked for", async () => {
        const response = await embed(event(request(TITAN_V2)), ctx, {});

        expect(response.statusCode).toBe(200);
        expect(sent).toEqual([{ inputText: TEXT }]);
        expect(data(response).dimension).toBe(1024);
    });

    it('refuses a width for a Bedrock model with no dimension parameter', async () => {
        // Titan Text v1 rejects a `dimensions` key; refusing here names the field
        // instead of surfacing Bedrock's rejection as a 500.
        resolveModelReference.mockResolvedValue(resolved('amazon.titan-embed-text-v1'));

        const response = await embed(
            event(request('amazon.titan-embed-text-v1', { dimension: 1536 })),
            ctx,
            {},
        );

        expect(response.statusCode).toBe(422);
        expect(JSON.parse(response.body).error.code).toBe('VALIDATION_ERROR');
        expect(fetchMock).not.toHaveBeenCalled();
    });
});
