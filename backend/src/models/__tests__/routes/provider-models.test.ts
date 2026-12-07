/**
 * Unit tests for the provider-model catalog endpoints:
 *
 *   GET /models/provider-models              (list-all-provider-models)
 *   GET /models/providers/{id}/models        (list-provider-models)
 *
 * Covers: OpenSearch primary path, DynamoDB fallback (filter / search / sort /
 * offset-cursor pagination), the ddb: cursor engine pin, cold-index fallback,
 * query validation, and the provider 404.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';
import type { ProviderModel } from '../../domain/models.js';

// ── Mocks ─────────────────────────────────────────────────────────────

const mockSearchProviderModels = vi.fn();
const mockListAllProviderModels = vi.fn();
const mockGetProvider = vi.fn();

vi.mock('../../infra/search-client.js', () => ({
    searchProviderModels: (...args: unknown[]) => mockSearchProviderModels(...args),
}));

vi.mock('../../infra/catalog-repository.js', () => ({
    listAllProviderModels: (...args: unknown[]) => mockListAllProviderModels(...args),
    getProvider: (...args: unknown[]) => mockGetProvider(...args),
}));

// ── Imports (after mocks) ─────────────────────────────────────────────

const { listAllProviderModels } = await import('../../api/routes/list-all-provider-models.js');
const { listProviderModels } = await import('../../api/routes/list-provider-models.js');

// ── Helpers ───────────────────────────────────────────────────────────

const ctx: RequestContext = {
    tenantId: 'test-tenant',
    userId: 'test-user',
    correlationId: 'test-corr-id',
} as RequestContext;

function makeEvent(query: Record<string, string> = {}): APIGatewayProxyEvent {
    return {
        httpMethod: 'GET',
        path: '/v1/models/provider-models',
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
        inputModalities: ['TEXT', 'IMAGE'],
        outputModalities: ['TEXT'],
        responseStreamingSupported: true,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: '2026-01-01T00:00:00Z',
        ...overrides,
    };
}

function makeDoc(overrides: Record<string, unknown> = {}) {
    return {
        tenant_id: 'test-tenant',
        entity_type: 'provider_model',
        id: 'bedrock/anthropic.claude-3-haiku',
        name: 'Claude 3 Haiku',
        status: 'active',
        capabilities: ['chat'],
        provider_id: 'bedrock',
        provider_model_id: 'anthropic.claude-3-haiku',
        provider_name: 'Anthropic',
        region: 'us-east-1',
        input_modalities: ['text', 'image'],
        output_modalities: ['text'],
        inference_types: ['ON_DEMAND'],
        streaming: true,
        last_synced_at: '2026-01-01T00:00:00Z',
        updated_at: '2026-01-01T00:00:00Z',
        ...overrides,
    };
}

function parseBody(result: { body: string }) {
    return JSON.parse(result.body) as {
        data: {
            items: Array<Record<string, unknown>>;
            pagination: { nextCursor: string | null; hasMore: boolean; pageSize?: number };
        };
        error?: { code: string };
    };
}

beforeEach(() => {
    mockSearchProviderModels.mockReset();
    mockListAllProviderModels.mockReset();
    mockGetProvider.mockReset();
});

// ── GET /provider-models (OpenSearch path) ────────────────────────────

describe('GET /models/provider-models — OpenSearch path', () => {
    it('maps OpenSearch documents to the camelCase wire shape', async () => {
        mockSearchProviderModels.mockResolvedValue({
            items: [makeDoc()],
            nextCursor: 'os-cursor',
            total: 1,
            pageSize: 20,
        });

        const result = await listAllProviderModels(makeEvent({ q: 'claude' }), ctx, {});
        expect(result.statusCode).toBe(200);
        const body = parseBody(result);
        expect(body.data.items).toHaveLength(1);
        expect(body.data.items[0]).toMatchObject({
            providerId: 'bedrock',
            providerModelId: 'anthropic.claude-3-haiku',
            modelName: 'Claude 3 Haiku',
            inputModalities: ['text', 'image'],
            responseStreamingSupported: true,
            capabilities: ['chat'],
        });
        expect(body.data.pagination.nextCursor).toBe('os-cursor');
        expect(mockListAllProviderModels).not.toHaveBeenCalled();
    });

    it('passes filters, sort, and pagination through to the search client', async () => {
        mockSearchProviderModels.mockResolvedValue({
            items: [makeDoc()],
            nextCursor: null,
            total: 1,
            pageSize: 10,
        });

        await listAllProviderModels(
            makeEvent({
                q: 'whisper',
                provider_id: 'fal',
                status: 'active,preview',
                input_modality: 'audio',
                output_modality: 'text',
                capability: 'transcribe',
                streaming: 'true',
                sort_by: 'last_synced_at',
                sort_order: 'desc',
                pageSize: '10',
                cursor: 'abc',
            }),
            ctx,
            {},
        );

        expect(mockSearchProviderModels).toHaveBeenCalledWith(
            'test-tenant',
            expect.objectContaining({
                query: 'whisper',
                providerId: 'fal',
                status: ['active', 'preview'],
                inputModality: 'audio',
                outputModality: 'text',
                capability: 'transcribe',
                streaming: true,
                sortBy: 'last_synced_at',
                sortOrder: 'desc',
                pageSize: 10,
                cursor: 'abc',
            }),
        );
    });

    it('falls back to DynamoDB when an UNFILTERED first page comes back empty (cold index)', async () => {
        mockSearchProviderModels.mockResolvedValue({
            items: [],
            nextCursor: null,
            total: 0,
            pageSize: 20,
        });
        mockListAllProviderModels.mockResolvedValue([makeRecord()]);

        const result = await listAllProviderModels(makeEvent(), ctx, {});
        const body = parseBody(result);
        expect(body.data.items).toHaveLength(1);
        expect(mockListAllProviderModels).toHaveBeenCalled();
    });

    it('does NOT fall back when a FILTERED page is empty (empty means no matches)', async () => {
        mockSearchProviderModels.mockResolvedValue({
            items: [],
            nextCursor: null,
            total: 0,
            pageSize: 20,
        });

        const result = await listAllProviderModels(makeEvent({ q: 'nothing' }), ctx, {});
        const body = parseBody(result);
        expect(body.data.items).toHaveLength(0);
        expect(mockListAllProviderModels).not.toHaveBeenCalled();
    });

    it('rejects invalid query params with 422', async () => {
        const result = await listAllProviderModels(makeEvent({ sort_by: 'bogus' }), ctx, {});
        expect(result.statusCode).toBe(422);
    });
});

// ── GET /provider-models (DynamoDB fallback) ──────────────────────────

describe('GET /models/provider-models — DynamoDB fallback', () => {
    const records = [
        makeRecord(),
        makeRecord({
            providerId: 'fal',
            providerModelId: 'fal-ai/wizper',
            modelName: 'Wizper',
            providerName: 'fal',
            inputModalities: ['audio'],
            outputModalities: ['text'],
            responseStreamingSupported: false,
            status: 'active',
            lastSyncedAt: '2026-02-01T00:00:00Z',
        }),
        makeRecord({
            providerModelId: 'amazon.titan-embed-text-v2',
            modelName: 'Titan Embeddings V2',
            providerName: 'Amazon',
            inputModalities: ['TEXT'],
            outputModalities: ['EMBEDDING'],
            responseStreamingSupported: false,
            status: 'deprecated',
            lastSyncedAt: '2025-12-01T00:00:00Z',
        }),
    ];

    beforeEach(() => {
        mockSearchProviderModels.mockRejectedValue(new Error('OpenSearch unavailable'));
        mockListAllProviderModels.mockResolvedValue(records);
    });

    it('applies the text search in memory', async () => {
        const result = await listAllProviderModels(makeEvent({ q: 'wizper' }), ctx, {});
        const body = parseBody(result);
        expect(body.data.items).toHaveLength(1);
        expect(body.data.items[0].providerModelId).toBe('fal-ai/wizper');
    });

    it('applies status + modality filters in memory (modalities lowercased)', async () => {
        const result = await listAllProviderModels(
            makeEvent({ status: 'deprecated', output_modality: 'embedding' }),
            ctx,
            {},
        );
        const body = parseBody(result);
        expect(body.data.items).toHaveLength(1);
        expect(body.data.items[0].providerModelId).toBe('amazon.titan-embed-text-v2');
        // Wire shape carries lowercased modalities regardless of source casing.
        expect(body.data.items[0].outputModalities).toEqual(['embedding']);
    });

    it('derives capabilities on fallback items (transcribe from audio→text)', async () => {
        const result = await listAllProviderModels(makeEvent({ capability: 'transcribe' }), ctx, {});
        const body = parseBody(result);
        expect(body.data.items).toHaveLength(1);
        expect(body.data.items[0].providerModelId).toBe('fal-ai/wizper');
    });

    it('sorts inline (last_synced_at desc) and paginates with a ddb: offset cursor', async () => {
        const page1 = parseBody(
            await listAllProviderModels(
                makeEvent({ sort_by: 'last_synced_at', sort_order: 'desc', pageSize: '2' }),
                ctx,
                {},
            ),
        );
        expect(page1.data.items.map((i) => i.providerModelId)).toEqual([
            'fal-ai/wizper',
            'anthropic.claude-3-haiku',
        ]);
        expect(page1.data.pagination.nextCursor).toBe('ddb:2');

        const page2 = parseBody(
            await listAllProviderModels(
                makeEvent({
                    sort_by: 'last_synced_at',
                    sort_order: 'desc',
                    pageSize: '2',
                    cursor: 'ddb:2',
                }),
                ctx,
                {},
            ),
        );
        expect(page2.data.items.map((i) => i.providerModelId)).toEqual([
            'amazon.titan-embed-text-v2',
        ]);
        expect(page2.data.pagination.nextCursor).toBeNull();
    });

    it('a ddb: cursor pins the sequence to DynamoDB without touching OpenSearch', async () => {
        mockSearchProviderModels.mockReset(); // would throw if called
        await listAllProviderModels(makeEvent({ cursor: 'ddb:1', pageSize: '2' }), ctx, {});
        expect(mockSearchProviderModels).not.toHaveBeenCalled();
    });
});

// ── GET /providers/{providerId}/models ────────────────────────────────

describe('GET /models/providers/{providerId}/models', () => {
    it('404s for an unknown provider', async () => {
        mockGetProvider.mockResolvedValue(null);
        const result = await listProviderModels(makeEvent(), ctx, { providerId: 'nope' });
        expect(result.statusCode).toBe(404);
    });

    it('scopes the query to the provider from the path', async () => {
        mockGetProvider.mockResolvedValue({ providerId: 'bedrock' });
        mockSearchProviderModels.mockResolvedValue({
            items: [makeDoc()],
            nextCursor: null,
            total: 1,
            pageSize: 20,
        });

        const result = await listProviderModels(makeEvent({ q: 'claude' }), ctx, {
            providerId: 'bedrock',
        });
        expect(result.statusCode).toBe(200);
        expect(mockSearchProviderModels).toHaveBeenCalledWith(
            'test-tenant',
            expect.objectContaining({ providerId: 'bedrock', query: 'claude' }),
        );
    });

    it('path provider wins over a conflicting provider_id query param', async () => {
        mockGetProvider.mockResolvedValue({ providerId: 'bedrock' });
        mockSearchProviderModels.mockResolvedValue({
            items: [],
            nextCursor: null,
            total: 0,
            pageSize: 20,
        });

        await listProviderModels(makeEvent({ provider_id: 'fal', q: 'x' }), ctx, {
            providerId: 'bedrock',
        });
        expect(mockSearchProviderModels).toHaveBeenCalledWith(
            'test-tenant',
            expect.objectContaining({ providerId: 'bedrock' }),
        );
    });
});


// ─── Partial matching + provider axes (DynamoDB fallback parity) ──────

describe('DynamoDB fallback — partial match ranking', () => {
    const records = [
        makeRecord({
            providerId: 'bedrock',
            providerModelId: 'twelvelabs.marengo-embed-3-0-v1:0',
            modelName: 'Marengo Embed 3.0',
            providerName: 'TwelveLabs',
        }),
        makeRecord({
            providerId: 'bedrock',
            providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
            modelName: 'Claude 3 Haiku',
            providerName: 'Anthropic',
        }),
        makeRecord({
            providerId: 'bedrock',
            providerModelId: 'some.marketing-model-v1:0',
            modelName: 'Widget Analyzer',
            providerName: 'Marvel Labs',
        }),
    ];

    beforeEach(() => {
        mockSearchProviderModels.mockRejectedValue(new Error('OpenSearch unavailable'));
        mockListAllProviderModels.mockResolvedValue(records);
    });

    it('matches a partial word ("Mar" finds Marengo)', async () => {
        const body = parseBody(await listAllProviderModels(makeEvent({ q: 'Mar' }), ctx, {}));
        const ids = body.data.items.map((i) => i.providerModelId);
        expect(ids).toContain('twelvelabs.marengo-embed-3-0-v1:0');
    });

    it('is case-insensitive', async () => {
        const lower = parseBody(await listAllProviderModels(makeEvent({ q: 'mar' }), ctx, {}));
        const upper = parseBody(await listAllProviderModels(makeEvent({ q: 'MAR' }), ctx, {}));
        expect(lower.data.items.length).toBe(upper.data.items.length);
        expect(lower.data.items.length).toBeGreaterThan(0);
    });

    it('ranks a name match above an id-only or publisher-only match', async () => {
        // "mar" hits the Marengo NAME, and separately the "marketing" ID /
        // "Marvel" publisher of Widget Analyzer (one row, two weak signals).
        // The name hit must come first.
        const body = parseBody(await listAllProviderModels(makeEvent({ q: 'mar' }), ctx, {}));
        expect(body.data.items.map((i) => i.modelName)).toEqual([
            'Marengo Embed 3.0',
            'Widget Analyzer',
        ]);
    });

    it('matches an id substring when the name does not contain the term', async () => {
        const body = parseBody(
            await listAllProviderModels(makeEvent({ q: 'haiku-20240307' }), ctx, {})
        );
        expect(body.data.items.map((i) => i.providerModelId)).toEqual([
            'anthropic.claude-3-haiku-20240307-v1:0',
        ]);
    });

    it('an explicit column sort overrides relevance ordering', async () => {
        // Deliberately `desc`: name-ascending happens to agree with relevance
        // here (Marengo ranks first either way), so only the reversed order
        // proves the requested sort actually displaced relevance.
        const body = parseBody(
            await listAllProviderModels(
                makeEvent({ q: 'mar', sort_by: 'name', sort_order: 'desc' }),
                ctx,
                {}
            )
        );
        expect(body.data.items.map((i) => i.modelName)).toEqual([
            'Widget Analyzer',
            'Marengo Embed 3.0',
        ]);
    });

    it('filters by MODEL provider (publisher), not the inference provider', async () => {
        const body = parseBody(
            await listAllProviderModels(makeEvent({ model_provider: 'Anthropic' }), ctx, {})
        );
        expect(body.data.items.map((i) => i.providerName)).toEqual(['Anthropic']);
    });

    it('sorts by the model provider', async () => {
        const body = parseBody(
            await listAllProviderModels(
                makeEvent({ sort_by: 'provider_name', sort_order: 'asc' }),
                ctx,
                {}
            )
        );
        expect(body.data.items.map((i) => i.providerName)).toEqual([
            'Anthropic',
            'Marvel Labs',
            'TwelveLabs',
        ]);
    });
});


// ─── Fallback must not switch engines mid-sequence ────────────────────

describe('DynamoDB fallback — engine consistency across a page sequence', () => {
    beforeEach(() => {
        mockListAllProviderModels.mockResolvedValue([makeRecord()]);
    });

    it('falls back on the FIRST page when OpenSearch is unavailable', async () => {
        mockSearchProviderModels.mockRejectedValue(new Error('OpenSearch unavailable'));

        const result = await listAllProviderModels(makeEvent(), ctx, {});
        expect(result.statusCode).toBe(200);
        expect(parseBody(result).data.items.length).toBe(1);
    });

    it('honours a ddb: cursor by staying on the fallback engine', async () => {
        mockSearchProviderModels.mockRejectedValue(new Error('OpenSearch unavailable'));

        const result = await listAllProviderModels(makeEvent({ cursor: 'ddb:0' }), ctx, {});
        expect(result.statusCode).toBe(200);
    });

    it('refuses to fall back mid-sequence when given an OpenSearch cursor', async () => {
        // The cursor is a search_after token the fallback cannot read; it would
        // decode as offset 0 and re-serve page one, so the caller's infinite
        // scroll would append duplicates instead of the next page. Failing is
        // the honest answer.
        mockSearchProviderModels.mockRejectedValue(new Error('OpenSearch unavailable'));

        await expect(
            listAllProviderModels(makeEvent({ cursor: 'W3sibmFtZSI6IngifV0=' }), ctx, {})
        ).rejects.toThrow('OpenSearch unavailable');
        expect(mockListAllProviderModels).not.toHaveBeenCalled();
    });
});

// ─── Status filter validation ─────────────────────────────────────────

describe('GET /models/provider-models — status validation', () => {
    beforeEach(() => {
        mockSearchProviderModels.mockResolvedValue({ items: [], total: 0, pageSize: 20 });
    });

    it('accepts a comma-separated list of known statuses', async () => {
        const result = await listAllProviderModels(
            makeEvent({ status: 'active,deprecated' }),
            ctx,
            {}
        );
        expect(result.statusCode).toBe(200);
    });

    it('rejects an unknown status rather than silently narrowing the results', async () => {
        const result = await listAllProviderModels(
            makeEvent({ status: 'active,depreciated' }),
            ctx,
            {}
        );
        expect(result.statusCode).toBe(422);
    });
});

// ── Not-invocable models (ElevenLabs sts/ttv/realtime) ─────────────────

describe('catalog rows publish unsupportedReason', () => {
    const REASON = 'voice changer (speech-to-speech) is not supported yet';

    it('OpenSearch documents carry the reason and a MODEL_NOT_INVOCABLE testBlocked', async () => {
        mockSearchProviderModels.mockResolvedValue({
            items: [
                makeDoc({
                    provider_id: 'elevenlabs',
                    provider_model_id: 'eleven_multilingual_sts_v2',
                    input_modalities: ['audio'],
                    output_modalities: ['audio'],
                    unsupported_reason: REASON,
                }),
                makeDoc({ unsupported_reason: null }),
            ],
            nextCursor: null,
            total: 2,
            pageSize: 20,
        });

        const [blocked, ok] = parseBody(await listAllProviderModels(makeEvent({ q: 'x' }), ctx, {}))
            .data.items;
        expect(blocked.unsupportedReason).toBe(REASON);
        expect(blocked.testBlocked).toMatchObject({ code: 'MODEL_NOT_INVOCABLE' });
        expect(ok).not.toHaveProperty('unsupportedReason');
        expect(ok).not.toHaveProperty('testBlocked');
    });

    it('the provider-scoped route (DynamoDB fallback) carries it too', async () => {
        mockGetProvider.mockResolvedValue({ providerId: 'elevenlabs' });
        mockSearchProviderModels.mockRejectedValue(new Error('OpenSearch unavailable'));
        mockListAllProviderModels.mockResolvedValue([
            makeRecord({
                providerId: 'elevenlabs',
                providerModelId: 'eleven_ttv_v3',
                inputModalities: ['text'],
                outputModalities: ['audio'],
                unsupportedReason: REASON,
            }),
        ]);

        const [item] = parseBody(
            await listProviderModels(makeEvent(), ctx, { providerId: 'elevenlabs' }),
        ).data.items;
        expect(item.unsupportedReason).toBe(REASON);
        expect(item.testBlocked).toMatchObject({ code: 'MODEL_NOT_INVOCABLE' });
    });
});

describe('catalog rows publish provider access and details (AudioShake)', () => {
    const details = {
        category: 'speechSeparation',
        description: 'One track per speaker.',
        creditsPerMinute: 10,
        maxDurationSeconds: 5400,
        outputFormats: ['wav', 'mp3'],
        supportedLanguages: ['en', 'fr'],
    };

    it('the OpenSearch path maps the flat snake_case fields, only when present', async () => {
        mockSearchProviderModels.mockResolvedValue({
            items: [
                makeDoc({
                    provider_id: 'audioshake',
                    provider_model_id: 'multi_voice',
                    input_modalities: ['audio', 'video'],
                    output_modalities: ['audio'],
                    access: 'request_access',
                    category: details.category,
                    description: details.description,
                    credits_per_minute: details.creditsPerMinute,
                    max_duration_seconds: details.maxDurationSeconds,
                    output_formats: details.outputFormats,
                    supported_languages: details.supportedLanguages,
                }),
                // What the indexer writes for a provider with no such details.
                makeDoc({
                    access: 'enabled',
                    description: '',
                    category: null,
                    credits_per_minute: null,
                    max_duration_seconds: null,
                    output_formats: null,
                    supported_languages: null,
                }),
            ],
            nextCursor: null,
            total: 2,
            pageSize: 20,
        });

        const [gated, plain] = parseBody(await listAllProviderModels(makeEvent({ q: 'x' }), ctx, {}))
            .data.items;
        expect(gated).toMatchObject({ access: 'request_access', ...details });
        expect(gated.testBlocked).toMatchObject({ code: 'MODEL_ACCESS_REQUIRED' });

        expect(plain.access).toBe('enabled');
        for (const key of Object.keys(details)) expect(plain, key).not.toHaveProperty(key);
        expect(plain).not.toHaveProperty('testBlocked');
    });

    it('the DynamoDB fallback emits the same keys, reading the last three from audioAnalysis', async () => {
        mockSearchProviderModels.mockRejectedValue(new Error('OpenSearch unavailable'));
        mockListAllProviderModels.mockResolvedValue([
            makeRecord({
                providerId: 'audioshake',
                providerModelId: 'multi_voice',
                providerName: 'AudioShake',
                region: '',
                inputModalities: ['audio', 'video'],
                outputModalities: ['audio'],
                inferenceTypesSupported: ['ASYNC'],
                access: 'enabled',
                category: details.category,
                description: details.description,
                creditsPerMinute: details.creditsPerMinute,
                audioAnalysis: {
                    modelVersion: 'unversioned',
                    maxDurationSeconds: details.maxDurationSeconds,
                    outputFormats: details.outputFormats,
                    supportedLanguages: details.supportedLanguages,
                    mode: 'audio-separate',
                },
            }),
            makeRecord(),
        ]);

        const items = parseBody(await listAllProviderModels(makeEvent(), ctx, {})).data.items;
        const byId = new Map(items.map((i) => [i.providerModelId, i]));

        expect(byId.get('multi_voice')).toMatchObject({ access: 'enabled', ...details });
        // Async-only: the server says why a direct test is impossible.
        expect(byId.get('multi_voice')?.testBlocked).toMatchObject({ code: 'ASYNC_ONLY' });
        // A row with none of these carries none of the keys, not zeros or empties.
        const plain = byId.get('anthropic.claude-3-haiku')!;
        for (const key of ['access', ...Object.keys(details)]) {
            expect(plain, key).not.toHaveProperty(key);
        }
    });

    it('passes the access filter to the search client', async () => {
        mockSearchProviderModels.mockResolvedValue({ items: [], nextCursor: null, total: 0, pageSize: 20 });

        await listAllProviderModels(makeEvent({ access: 'request_access' }), ctx, {});

        expect(mockSearchProviderModels).toHaveBeenCalledWith(
            'test-tenant',
            expect.objectContaining({ access: 'request_access' }),
        );
        // A filtered empty page means "no gated models", not a cold index.
        expect(mockListAllProviderModels).not.toHaveBeenCalled();
    });

    it('the DynamoDB fallback treats a row with no access as enabled', async () => {
        mockGetProvider.mockResolvedValue({ providerId: 'audioshake' });
        mockSearchProviderModels.mockRejectedValue(new Error('OpenSearch unavailable'));
        mockListAllProviderModels.mockResolvedValue([
            makeRecord({ providerModelId: 'gated', access: 'request_access' }),
            makeRecord({ providerModelId: 'enabled', access: 'enabled' }),
            makeRecord({ providerModelId: 'legacy' }),
        ]);

        const ids = async (access: string) =>
            parseBody(await listProviderModels(makeEvent({ access }), ctx, { providerId: 'audioshake' }))
                .data.items.map((i) => i.providerModelId)
                .sort();

        expect(await ids('request_access')).toEqual(['gated']);
        expect(await ids('enabled')).toEqual(['enabled', 'legacy']);
    });

    it('rejects an unknown access value with 422 rather than returning an empty list', async () => {
        const result = await listAllProviderModels(makeEvent({ access: 'requestAccess' }), ctx, {});
        expect(result.statusCode).toBe(422);
        expect(mockSearchProviderModels).not.toHaveBeenCalled();
    });
});
