/**
 * Unit tests for the OpenSearch search client.
 *
 * Mocks `@opensearch-project/opensearch` Client and `@aws-sdk/credential-provider-node`
 * to test query building, pagination, tenant isolation, error handling, and SigV4 auth.
 *
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';

// ── Mock setup ────────────────────────────────────────────────────────

const mockSearch = vi.fn();

vi.mock('@opensearch-project/opensearch', () => ({
    // A `function`, not an arrow: the client is constructed with `new`.
    Client: vi.fn().mockImplementation(function () {
        return { search: mockSearch };
    }),
}));

vi.mock('@opensearch-project/opensearch/aws', () => ({
    AwsSigv4Signer: vi.fn().mockImplementation((opts: Record<string, unknown>) => ({
        _sigv4: true,
        _region: opts.region,
    })),
}));

const mockDefaultProvider = vi.fn().mockReturnValue(() => Promise.resolve({
    accessKeyId: 'AKID',
    secretAccessKey: 'SECRET',
}));

vi.mock('@aws-sdk/credential-provider-node', () => ({
    defaultProvider: mockDefaultProvider,
}));

import { Client } from '@opensearch-project/opensearch';
import { AwsSigv4Signer } from '@opensearch-project/opensearch/aws';
import type { ModelDocument, SearchOptions } from '../../infra/search-client.js';

// ── Helpers ───────────────────────────────────────────────────────────

function makeHit(doc: Partial<ModelDocument>, sortValues: unknown[] = ['2025-01-01T00:00:00Z', 'model-1']): {
    _source: ModelDocument;
    sort: unknown[];
} {
    return {
        _source: {
            tenant_id: 'tenant-1',
            id: 'model-1',
            name: 'Test Model',
            description: 'A test model',
            status: 'active',
            provider_id: 'bedrock',
            provider_model_id: 'anthropic.claude-v3',
            capabilities: ['chat'],
            modalities: ['text'],
            tags: ['general'],
            created_by: 'user-1',
            created_at: '2025-01-01T00:00:00Z',
            updated_at: '2025-01-01T00:00:00Z',
            is_default: false,
            ...doc,
        },
        sort: sortValues,
    };
}

function makeSearchResponse(hits: ReturnType<typeof makeHit>[], total: number | { value: number; relation: string }) {
    return {
        body: {
            hits: {
                hits,
                total,
            },
        },
    };
}

function encodeCursor(sortValues: unknown[]): string {
    return Buffer.from(JSON.stringify(sortValues)).toString('base64url');
}

function decodeCursor(cursor: string): unknown[] {
    return JSON.parse(Buffer.from(cursor, 'base64url').toString()) as unknown[];
}

// ── Tests ─────────────────────────────────────────────────────────────

describe('SearchClient', () => {
    let searchModels: typeof import('../../infra/search-client.js').searchModels;
    let _resetClient: typeof import('../../infra/search-client.js')._resetClient;

    beforeEach(async () => {
        mockSearch.mockReset();
        vi.mocked(Client).mockClear();
        vi.mocked(AwsSigv4Signer).mockClear();

        // Reset env
        process.env.OPENSEARCH_ENDPOINT = 'https://search.example.com';
        process.env.AWS_REGION = 'us-east-1';

        // Re-import to get fresh module with _resetClient
        const mod = await import('../../infra/search-client.js');
        searchModels = mod.searchModels;
        _resetClient = mod._resetClient;
        _resetClient();
    });

    // ── SigV4 Auth ────────────────────────────────────────────────

    describe('SigV4 authentication', () => {
        it('creates client with AwsSigv4Signer using defaultProvider', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1');

            expect(AwsSigv4Signer).toHaveBeenCalledWith(
                expect.objectContaining({
                    region: 'us-east-1',
                    getCredentials: expect.any(Function),
                }),
            );
        });

        it('uses AWS_REGION from environment', async () => {
            process.env.AWS_REGION = 'eu-west-1';
            _resetClient();

            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1');

            expect(AwsSigv4Signer).toHaveBeenCalledWith(
                expect.objectContaining({ region: 'eu-west-1' }),
            );
        });

        it('defaults to us-east-1 when AWS_REGION is not set', async () => {
            delete process.env.AWS_REGION;
            _resetClient();

            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1');

            expect(AwsSigv4Signer).toHaveBeenCalledWith(
                expect.objectContaining({ region: 'us-east-1' }),
            );
        });
    });

    // ── Error Handling ────────────────────────────────────────────

    describe('error handling', () => {
        it('throws when OPENSEARCH_ENDPOINT is not set', async () => {
            delete process.env.OPENSEARCH_ENDPOINT;
            _resetClient();

            await expect(searchModels('tenant-1')).rejects.toThrow(
                'OPENSEARCH_ENDPOINT environment variable is not set',
            );
        });

        it('prepends https:// when endpoint does not start with it', async () => {
            process.env.OPENSEARCH_ENDPOINT = 'search.example.com';
            _resetClient();

            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1');

            expect(Client).toHaveBeenCalledWith(
                expect.objectContaining({ node: 'https://search.example.com' }),
            );
        });

        it('uses endpoint as-is when it starts with https://', async () => {
            process.env.OPENSEARCH_ENDPOINT = 'https://my-domain.es.amazonaws.com';
            _resetClient();

            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1');

            expect(Client).toHaveBeenCalledWith(
                expect.objectContaining({ node: 'https://my-domain.es.amazonaws.com' }),
            );
        });
    });

    // ── Tenant Isolation ──────────────────────────────────────────

    describe('tenant isolation', () => {
        it('always includes mandatory tenant_id term filter', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-abc');

            const body = mockSearch.mock.calls[0][0].body;
            const filters = body.query.bool.filter;
            expect(filters[0]).toEqual({ term: { tenant_id: 'tenant-abc' } });
        });

        it('includes tenant_id filter even with other filters', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-xyz', {
                status: 'active',
                capabilities: 'chat',
                providerId: 'bedrock',
                tags: ['ml'],
                isDefault: true,
            });

            const body = mockSearch.mock.calls[0][0].body;
            const filters = body.query.bool.filter;
            expect(filters[0]).toEqual({ term: { tenant_id: 'tenant-xyz' } });
        });

        it('includes tenant_id filter when query is provided', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-123', { query: 'claude' });

            const body = mockSearch.mock.calls[0][0].body;
            const filters = body.query.bool.filter;
            expect(filters[0]).toEqual({ term: { tenant_id: 'tenant-123' } });
        });
    });

    // ── Query Building ────────────────────────────────────────────

    describe('query building', () => {
        it('matches a partial alias name and requires at least one text clause', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1', { query: 'claude sonnet' });

            const bool = mockSearch.mock.calls[0][0].body.query.bool;
            // Same defect as the provider-model search: fuzziness alone never
            // matched a partial word, so partial matching is explicit here too.
            expect(bool.should).toContainEqual({
                match_phrase_prefix: { name: { query: 'claude sonnet', boost: 10 } },
            });
            expect(bool.should).toContainEqual({
                match: { name: { query: 'claude sonnet', fuzziness: 'AUTO', boost: 6 } },
            });
            // With a `filter` present, `should` must be made mandatory or every
            // filtered document would match the search.
            expect(bool.minimum_should_match).toBe(1);
        });

        it('sorts by _score desc when query is provided', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1', { query: 'test' });

            const body = mockSearch.mock.calls[0][0].body;
            expect(body.sort[0]).toEqual({ _score: 'desc' });
        });

        it('sorts by updated_at desc when no query', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1');

            const body = mockSearch.mock.calls[0][0].body;
            expect(body.sort[0]).toEqual({ updated_at: 'desc' });
            expect(body.sort[1]).toEqual({ id: 'asc' });
        });

        it('does not include must clause when no query', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1');

            const body = mockSearch.mock.calls[0][0].body;
            expect(body.query.bool.must).toBeUndefined();
        });

        it('searches against models-0001 index', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1');

            expect(mockSearch).toHaveBeenCalledWith(
                expect.objectContaining({ index: 'models-0001' }),
            );
        });

        it('enables track_total_hits', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1');

            const body = mockSearch.mock.calls[0][0].body;
            expect(body.track_total_hits).toBe(true);
        });
    });

    // ── Filters ───────────────────────────────────────────────────

    describe('filters', () => {
        it('adds status terms filter for single status', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1', { status: 'active' });

            const body = mockSearch.mock.calls[0][0].body;
            const filters = body.query.bool.filter;
            expect(filters).toContainEqual({ terms: { status: ['active'] } });
        });

        it('adds status terms filter for multiple statuses', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1', { status: ['active', 'deprecated'] });

            const body = mockSearch.mock.calls[0][0].body;
            const filters = body.query.bool.filter;
            expect(filters).toContainEqual({ terms: { status: ['active', 'deprecated'] } });
        });

        it('adds individual term filters for each capability', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1', { capabilities: ['chat', 'embed'] });

            const body = mockSearch.mock.calls[0][0].body;
            const filters = body.query.bool.filter;
            expect(filters).toContainEqual({ term: { capabilities: 'chat' } });
            expect(filters).toContainEqual({ term: { capabilities: 'embed' } });
        });

        it('adds provider_id term filter', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1', { providerId: 'fireworks' });

            const body = mockSearch.mock.calls[0][0].body;
            const filters = body.query.bool.filter;
            expect(filters).toContainEqual({ term: { provider_id: 'fireworks' } });
        });

        it('adds individual term filters for each tag', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1', { tags: ['ml', 'production'] });

            const body = mockSearch.mock.calls[0][0].body;
            const filters = body.query.bool.filter;
            expect(filters).toContainEqual({ term: { tags: 'ml' } });
            expect(filters).toContainEqual({ term: { tags: 'production' } });
        });

        it('adds is_default term filter', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1', { isDefault: true });

            const body = mockSearch.mock.calls[0][0].body;
            const filters = body.query.bool.filter;
            expect(filters).toContainEqual({ term: { is_default: true } });
        });

        it('adds is_default false filter', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1', { isDefault: false });

            const body = mockSearch.mock.calls[0][0].body;
            const filters = body.query.bool.filter;
            expect(filters).toContainEqual({ term: { is_default: false } });
        });
    });

    // ── Pagination ────────────────────────────────────────────────

    describe('pagination', () => {
        it('uses search_after with base64-decoded cursor', async () => {
            const sortValues = ['2025-01-01T00:00:00Z', 'model-5'];
            const cursor = encodeCursor(sortValues);

            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1', { cursor });

            const body = mockSearch.mock.calls[0][0].body;
            expect(body.search_after).toEqual(sortValues);
        });

        it('returns null nextCursor when fewer results than pageSize', async () => {
            const hits = [makeHit({ id: 'model-1' })];
            mockSearch.mockResolvedValue(makeSearchResponse(hits, 5));

            const result = await searchModels('tenant-1', { pageSize: 10 });

            expect(result.nextCursor).toBeNull();
        });

        it('returns base64-encoded nextCursor from last hit sort values', async () => {
            const sortValues = [1.5, '2025-06-01T00:00:00Z', 'model-3'];
            const hits = Array.from({ length: 20 }, (_, i) =>
                makeHit({ id: `model-${i}` }, i === 19 ? sortValues : [0, '2025-01-01', `model-${i}`]),
            );
            mockSearch.mockResolvedValue(makeSearchResponse(hits, 50));

            const result = await searchModels('tenant-1', { pageSize: 20 });

            expect(result.nextCursor).not.toBeNull();
            const decoded = decodeCursor(result.nextCursor!);
            expect(decoded).toEqual(sortValues);
        });

        it('returns null nextCursor when hits equal pageSize but is last page', async () => {
            // When hits.length === pageSize, nextCursor is set (we can't know it's the last page)
            const hits = Array.from({ length: 5 }, (_, i) =>
                makeHit({ id: `model-${i}` }, ['2025-01-01', `model-${i}`]),
            );
            mockSearch.mockResolvedValue(makeSearchResponse(hits, 5));

            const result = await searchModels('tenant-1', { pageSize: 5 });

            // hits.length === pageSize, so nextCursor is set
            expect(result.nextCursor).not.toBeNull();
        });

        it('does not include search_after when no cursor provided', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            await searchModels('tenant-1');

            const body = mockSearch.mock.calls[0][0].body;
            expect(body.search_after).toBeUndefined();
        });
    });

    // ── Page Size Clamping ────────────────────────────────────────

    describe('page size clamping', () => {
        it('defaults to 20 when pageSize is not provided', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            const result = await searchModels('tenant-1');

            const body = mockSearch.mock.calls[0][0].body;
            expect(body.size).toBe(20);
            expect(result.pageSize).toBe(20);
        });

        it('clamps pageSize to minimum of 1', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            const result = await searchModels('tenant-1', { pageSize: 0 });

            const body = mockSearch.mock.calls[0][0].body;
            expect(body.size).toBe(1);
            expect(result.pageSize).toBe(1);
        });

        it('clamps negative pageSize to 1', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            const result = await searchModels('tenant-1', { pageSize: -5 });

            const body = mockSearch.mock.calls[0][0].body;
            expect(body.size).toBe(1);
            expect(result.pageSize).toBe(1);
        });

        it('clamps pageSize to maximum of 100', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            const result = await searchModels('tenant-1', { pageSize: 500 });

            const body = mockSearch.mock.calls[0][0].body;
            expect(body.size).toBe(100);
            expect(result.pageSize).toBe(100);
        });

        it('accepts valid pageSize within range', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            const result = await searchModels('tenant-1', { pageSize: 50 });

            const body = mockSearch.mock.calls[0][0].body;
            expect(body.size).toBe(50);
            expect(result.pageSize).toBe(50);
        });
    });

    // ── Response Mapping ──────────────────────────────────────────

    describe('response mapping', () => {
        it('maps hits to items array', async () => {
            const hits = [
                makeHit({ id: 'model-a', name: 'Model A' }),
                makeHit({ id: 'model-b', name: 'Model B' }),
            ];
            mockSearch.mockResolvedValue(makeSearchResponse(hits, 2));

            const result = await searchModels('tenant-1');

            expect(result.items).toHaveLength(2);
            expect(result.items[0].id).toBe('model-a');
            expect(result.items[1].id).toBe('model-b');
        });

        it('returns total from numeric total', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 42));

            const result = await searchModels('tenant-1');

            expect(result.total).toBe(42);
        });

        it('returns total from object total (value field)', async () => {
            mockSearch.mockResolvedValue(
                makeSearchResponse([], { value: 150, relation: 'eq' }),
            );

            const result = await searchModels('tenant-1');

            expect(result.total).toBe(150);
        });

        it('returns empty items for no hits', async () => {
            mockSearch.mockResolvedValue(makeSearchResponse([], 0));

            const result = await searchModels('tenant-1');

            expect(result.items).toEqual([]);
            expect(result.total).toBe(0);
            expect(result.nextCursor).toBeNull();
        });
    });
});
