/**
 * Unit tests for GET /models/provider-models/facets.
 *
 * The two provider axes are distinct — the platform serving a model (bedrock,
 * fal) versus who published it (Anthropic, Amazon) — so each gets its own facet
 * list. Covers the aggregation path, provider scoping, and the DynamoDB fallback
 * (used when the index is cold, mirroring the list endpoint).
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';
import type { ProviderModel } from '../../domain/models.js';

const mockSearchProviderModelFacets = vi.fn();
const mockListAllProviderModels = vi.fn();

vi.mock('../../infra/search-client.js', () => ({
    searchProviderModelFacets: (...args: unknown[]) => mockSearchProviderModelFacets(...args),
}));

vi.mock('../../infra/catalog-repository.js', () => ({
    listAllProviderModels: (...args: unknown[]) => mockListAllProviderModels(...args),
}));

const { providerModelFacets } = await import('../../api/routes/provider-model-facets.js');

const ctx: RequestContext = {
    tenantId: 'test-tenant',
    userId: 'test-user',
    correlationId: 'test-corr-id',
} as RequestContext;

function makeEvent(query: Record<string, string> = {}): APIGatewayProxyEvent {
    return {
        httpMethod: 'GET',
        path: '/v1/models/provider-models/facets',
        body: null,
        headers: {},
        multiValueHeaders: {},
        isBase64Encoded: false,
        pathParameters: null,
        queryStringParameters: Object.keys(query).length > 0 ? query : null,
        multiValueQueryStringParameters: null,
        stageVariables: null,
        requestContext: {} as APIGatewayProxyEvent['requestContext'],
        resource: '',
    };
}

function makeRecord(overrides: Partial<ProviderModel> = {}): ProviderModel {
    return {
        providerId: 'bedrock',
        tenantId: 'test-tenant',
        providerModelId: 'anthropic.claude-3-haiku',
        modelName: 'Claude 3 Haiku',
        providerName: 'Anthropic',
        region: 'us-east-1',
        inputModalities: ['TEXT'],
        outputModalities: ['TEXT'],
        responseStreamingSupported: true,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: '2026-01-01T00:00:00Z',
        ...overrides,
    };
}

function parseBody(result: { body: string }) {
    return JSON.parse(result.body) as {
        data: {
            inferenceProviders: Array<{ value: string; count: number }>;
            modelProviders: Array<{ value: string; count: number }>;
        };
        error?: { code: string };
    };
}

beforeEach(() => {
    mockSearchProviderModelFacets.mockReset();
    mockListAllProviderModels.mockReset();
});

describe('GET /models/provider-models/facets', () => {
    it('returns both provider axes from the aggregation', async () => {
        mockSearchProviderModelFacets.mockResolvedValue({
            inferenceProviders: [{ value: 'bedrock', count: 119 }],
            modelProviders: [
                { value: 'Anthropic', count: 15 },
                { value: 'Amazon', count: 30 },
            ],
        });

        const result = await providerModelFacets(makeEvent(), ctx, {});
        expect(result.statusCode).toBe(200);
        const body = parseBody(result);
        expect(body.data.inferenceProviders).toEqual([{ value: 'bedrock', count: 119 }]);
        expect(body.data.modelProviders.map((f) => f.value)).toEqual(['Anthropic', 'Amazon']);
        expect(mockListAllProviderModels).not.toHaveBeenCalled();
    });

    it('scopes the aggregation to one inference provider when asked', async () => {
        mockSearchProviderModelFacets.mockResolvedValue({
            inferenceProviders: [{ value: 'bedrock', count: 5 }],
            modelProviders: [{ value: 'Anthropic', count: 5 }],
        });

        await providerModelFacets(makeEvent({ provider_id: 'bedrock' }), ctx, {});
        expect(mockSearchProviderModelFacets).toHaveBeenCalledWith('test-tenant', 'bedrock');
    });

    it('prefers the provider from the path over a query param', async () => {
        mockSearchProviderModelFacets.mockResolvedValue({
            inferenceProviders: [{ value: 'fal', count: 1 }],
            modelProviders: [{ value: 'fal', count: 1 }],
        });

        await providerModelFacets(makeEvent({ provider_id: 'bedrock' }), ctx, { providerId: 'fal' });
        expect(mockSearchProviderModelFacets).toHaveBeenCalledWith('test-tenant', 'fal');
    });

    it('falls back to DynamoDB when the aggregation fails', async () => {
        mockSearchProviderModelFacets.mockRejectedValue(new Error('OpenSearch unavailable'));
        mockListAllProviderModels.mockResolvedValue([
            makeRecord(),
            makeRecord({ providerModelId: 'anthropic.claude-sonnet' }),
            makeRecord({ providerModelId: 'amazon.nova-micro', providerName: 'Amazon' }),
        ]);

        const body = parseBody(await providerModelFacets(makeEvent(), ctx, {}));
        // Most frequent first.
        expect(body.data.modelProviders).toEqual([
            { value: 'Anthropic', count: 2 },
            { value: 'Amazon', count: 1 },
        ]);
        expect(body.data.inferenceProviders).toEqual([{ value: 'bedrock', count: 3 }]);
    });

    it('falls back when the aggregation is empty (a cold index, not an empty catalog)', async () => {
        mockSearchProviderModelFacets.mockResolvedValue({
            inferenceProviders: [],
            modelProviders: [],
        });
        mockListAllProviderModels.mockResolvedValue([makeRecord()]);

        const body = parseBody(await providerModelFacets(makeEvent(), ctx, {}));
        expect(body.data.modelProviders).toEqual([{ value: 'Anthropic', count: 1 }]);
    });

    it('502s when neither source can answer', async () => {
        mockSearchProviderModelFacets.mockRejectedValue(new Error('down'));
        mockListAllProviderModels.mockRejectedValue(new Error('also down'));

        const result = await providerModelFacets(makeEvent(), ctx, {});
        expect(result.statusCode).toBe(502);
        expect(JSON.parse(result.body).error.code).toBe('FACETS_UNAVAILABLE');
    });

    it('omits blank publisher values rather than offering an empty filter option', async () => {
        mockSearchProviderModelFacets.mockRejectedValue(new Error('down'));
        mockListAllProviderModels.mockResolvedValue([
            makeRecord(),
            makeRecord({ providerModelId: 'x.y', providerName: '' }),
        ]);

        const body = parseBody(await providerModelFacets(makeEvent(), ctx, {}));
        expect(body.data.modelProviders).toEqual([{ value: 'Anthropic', count: 1 }]);
    });
});
