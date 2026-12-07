/**
 * Unit tests for searchProviderModels — provider-model catalog queries against
 * OpenSearch, plus the alias search's entity_type isolation.
 *
 * Query-building focus: tenant isolation, the entity_type discriminator, facet
 * filters, sort mapping (name → name.keyword), relevance vs explicit sort, and
 * search_after cursor round-tripping.
 */

import { describe, it, expect, beforeAll, beforeEach, vi } from 'vitest';

// ── Mock setup ────────────────────────────────────────────────────────

const mockSearch = vi.fn();

vi.mock('@opensearch-project/opensearch', () => ({
    // A `function`, not an arrow: the client is constructed with `new`.
    Client: vi.fn().mockImplementation(function () {
        return { search: mockSearch };
    }),
}));

vi.mock('@opensearch-project/opensearch/aws', () => ({
    AwsSigv4Signer: vi.fn().mockImplementation(() => ({ _sigv4: true })),
}));

vi.mock('@aws-sdk/credential-provider-node', () => ({
    defaultProvider: vi
        .fn()
        .mockReturnValue(() =>
            Promise.resolve({ accessKeyId: 'AKID', secretAccessKey: 'SECRET' }),
        ),
}));

import type { ProviderModelDocument } from '../../infra/search-client.js';

// ── Helpers ───────────────────────────────────────────────────────────

function makeHit(
    doc: Partial<ProviderModelDocument>,
    sortValues: unknown[] = ['claude 3 haiku', 'bedrock/anthropic.claude-3-haiku'],
) {
    return {
        _source: {
            tenant_id: 'tenant-1',
            entity_type: 'provider_model' as const,
            id: 'bedrock/anthropic.claude-3-haiku',
            name: 'Claude 3 Haiku',
            status: 'active' as const,
            capabilities: ['chat' as const],
            provider_id: 'bedrock',
            provider_model_id: 'anthropic.claude-3-haiku',
            provider_name: 'Anthropic',
            region: 'us-east-1',
            input_modalities: ['text'],
            output_modalities: ['text'],
            inference_types: ['ON_DEMAND'],
            streaming: true,
            last_synced_at: '2026-01-01T00:00:00Z',
            updated_at: '2026-01-01T00:00:00Z',
            ...doc,
        },
        sort: sortValues,
    };
}

function makeSearchResponse(hits: ReturnType<typeof makeHit>[], total: number) {
    return { body: { hits: { hits, total } } };
}

/** Extract the bool query filters from the last search call. */
function lastQuery(): {
    filter: Array<Record<string, unknown>>;
    must?: Array<Record<string, unknown>>;
    should?: Array<Record<string, unknown>>;
    minimumShouldMatch?: number;
    must_not?: Array<Record<string, unknown>>;
    sort: Array<Record<string, unknown>>;
    body: Record<string, unknown>;
} {
    const body = mockSearch.mock.calls.at(-1)?.[0]?.body as Record<string, unknown>;
    const bool = (body.query as { bool: Record<string, unknown> }).bool;
    return {
        filter: (bool.filter ?? []) as Array<Record<string, unknown>>,
        must: bool.must as Array<Record<string, unknown>> | undefined,
        should: bool.should as Array<Record<string, unknown>> | undefined,
        minimumShouldMatch: bool.minimum_should_match as number | undefined,
        must_not: bool.must_not as Array<Record<string, unknown>> | undefined,
        sort: body.sort as Array<Record<string, unknown>>,
        body,
    };
}

// ── Tests ─────────────────────────────────────────────────────────────

describe('searchProviderModels', () => {
    let searchProviderModels: typeof import('../../infra/search-client.js').searchProviderModels;
    let searchModels: typeof import('../../infra/search-client.js').searchModels;
    let _resetClient: typeof import('../../infra/search-client.js')._resetClient;

    // The dynamic import pays the module-transform cost exactly once; under
    // full-suite contention that first transform blew the 10s default hook
    // timeout when it ran inside beforeEach (load-sensitivity ticket). Do it
    // in beforeAll with an explicit budget instead.
    beforeAll(async () => {
        const mod = await import('../../infra/search-client.js');
        searchProviderModels = mod.searchProviderModels;
        searchModels = mod.searchModels;
        _resetClient = mod._resetClient;
    }, 30_000);

    beforeEach(() => {
        mockSearch.mockReset();
        process.env.OPENSEARCH_ENDPOINT = 'https://search.example.com';
        process.env.AWS_REGION = 'us-east-1';
        delete process.env.OPENSEARCH_ROLE_ARN;
        _resetClient();
    });

    it('always filters by tenant_id AND entity_type=provider_model', async () => {
        mockSearch.mockResolvedValue(makeSearchResponse([], 0));

        await searchProviderModels('tenant-1');

        const { filter } = lastQuery();
        expect(filter).toContainEqual({ term: { tenant_id: 'tenant-1' } });
        expect(filter).toContainEqual({ term: { entity_type: 'provider_model' } });
    });

    it('applies provider/status/modality/capability/streaming filters', async () => {
        mockSearch.mockResolvedValue(makeSearchResponse([], 0));

        await searchProviderModels('tenant-1', {
            providerId: 'fal',
            status: ['active', 'preview'],
            inputModality: 'AUDIO',
            outputModality: 'Text',
            capability: 'transcribe',
            streaming: false,
        });

        const { filter } = lastQuery();
        expect(filter).toContainEqual({ term: { provider_id: 'fal' } });
        expect(filter).toContainEqual({ terms: { status: ['active', 'preview'] } });
        // Modality inputs are lowercased before the term filter.
        expect(filter).toContainEqual({ term: { input_modalities: 'audio' } });
        expect(filter).toContainEqual({ term: { output_modalities: 'text' } });
        expect(filter).toContainEqual({ term: { capabilities: 'transcribe' } });
        expect(filter).toContainEqual({ term: { streaming: false } });
    });

    it('filters gated models by an exact access term', async () => {
        mockSearch.mockResolvedValue(makeSearchResponse([], 0));

        await searchProviderModels('tenant-1', { access: 'request_access' });

        expect(lastQuery().filter).toContainEqual({ term: { access: 'request_access' } });
    });

    it('filters enabled models by an exact access term', async () => {
        mockSearch.mockResolvedValue(makeSearchResponse([], 0));

        await searchProviderModels('tenant-1', { access: 'enabled' });

        expect(lastQuery().filter).toContainEqual({ term: { access: 'enabled' } });
        expect(JSON.stringify(lastQuery().filter)).not.toContain('exists');
    });

    it('adds no access clause when the filter is not set', async () => {
        mockSearch.mockResolvedValue(makeSearchResponse([], 0));

        await searchProviderModels('tenant-1');

        expect(JSON.stringify(lastQuery().filter)).not.toContain('access');
    });

    it('matches a PARTIAL name and ranks name hits above id hits', async () => {
        // The regression this replaces: `fuzziness` is an edit distance, not a
        // prefix, so "Mar" was four insertions from "Marengo" and matched
        // nothing — while `provider_model_id` (a keyword field) only ever
        // matched its whole value.
        mockSearch.mockResolvedValue(makeSearchResponse([], 0));

        await searchProviderModels('tenant-1', { query: 'Mar' });

        const { should, minimumShouldMatch, sort } = lastQuery();
        expect(minimumShouldMatch).toBe(1);

        // Prefix-of-word on the name carries the top boost.
        expect(should).toContainEqual({
            match_phrase_prefix: { name: { query: 'Mar', boost: 10 } },
        });
        // Typo tolerance stays available, below exact prefix matching.
        expect(should).toContainEqual({
            match: { name: { query: 'Mar', fuzziness: 'AUTO', boost: 6 } },
        });
        // Infix on the full name, case-insensitively.
        expect(should).toContainEqual({
            wildcard: { 'name.keyword': { value: '*Mar*', case_insensitive: true, boost: 4 } },
        });

        // The id is searchable by substring but must not outrank a name match.
        const idClause = should?.find(
            (clause) => (clause.wildcard as Record<string, unknown>)?.provider_model_id
        );
        const idBoost = (
            (idClause?.wildcard as Record<string, { boost: number }>)?.provider_model_id
        )?.boost;
        expect(idBoost).toBeLessThan(4);

        expect(sort[0]).toEqual({ _score: 'desc' });
        expect(sort[1]).toEqual({ id: 'asc' });
    });

    it('escapes wildcard metacharacters in the query', async () => {
        mockSearch.mockResolvedValue(makeSearchResponse([], 0));

        await searchProviderModels('tenant-1', { query: 'v1:0*' });

        const { should } = lastQuery();
        expect(should).toContainEqual({
            wildcard: { 'name.keyword': { value: '*v1:0\\**', case_insensitive: true, boost: 4 } },
        });
    });

    it('filters by MODEL provider (the publisher) independently of the inference provider', async () => {
        mockSearch.mockResolvedValue(makeSearchResponse([], 0));

        await searchProviderModels('tenant-1', { providerId: 'bedrock', modelProvider: 'Anthropic' });

        const { filter } = lastQuery();
        expect(filter).toContainEqual({ term: { provider_id: 'bedrock' } });
        expect(filter).toContainEqual({ term: { provider_name: 'Anthropic' } });
    });

    it('sorts by the model provider', async () => {
        mockSearch.mockResolvedValue(makeSearchResponse([], 0));

        await searchProviderModels('tenant-1', { sortBy: 'provider_name', sortOrder: 'desc' });

        expect(lastQuery().sort[0]).toEqual({ provider_name: 'desc' });
    });

    it('an explicit column sort wins over relevance, mapping name → name.keyword', async () => {
        mockSearch.mockResolvedValue(makeSearchResponse([], 0));

        await searchProviderModels('tenant-1', { query: 'claude', sortBy: 'name', sortOrder: 'desc' });

        const { sort } = lastQuery();
        expect(sort[0]).toEqual({ 'name.keyword': 'desc' });
        expect(sort[1]).toEqual({ id: 'asc' });
    });

    it('defaults to name.keyword asc without a query', async () => {
        mockSearch.mockResolvedValue(makeSearchResponse([], 0));

        await searchProviderModels('tenant-1');

        const { sort } = lastQuery();
        expect(sort[0]).toEqual({ 'name.keyword': 'asc' });
    });

    it('round-trips the search_after cursor', async () => {
        const sortValues = ['claude 3 haiku', 'bedrock/anthropic.claude-3-haiku'];
        mockSearch.mockResolvedValue(makeSearchResponse([makeHit({}, sortValues)], 100));

        const first = await searchProviderModels('tenant-1', { pageSize: 1 });
        expect(first.nextCursor).not.toBeNull();

        mockSearch.mockResolvedValue(makeSearchResponse([], 100));
        await searchProviderModels('tenant-1', { pageSize: 1, cursor: first.nextCursor! });

        const { body } = lastQuery();
        expect(body.search_after).toEqual(sortValues);
    });

    it('returns no cursor on a short (final) page', async () => {
        mockSearch.mockResolvedValue(makeSearchResponse([makeHit({})], 1));
        const result = await searchProviderModels('tenant-1', { pageSize: 20 });
        expect(result.nextCursor).toBeNull();
        expect(result.total).toBe(1);
    });

    it('alias search matches alias documents by a positive entity_type term', async () => {
        mockSearch.mockResolvedValue(makeSearchResponse([], 0));

        await searchModels('tenant-1', { query: 'anything' });

        const { filter, must_not } = lastQuery();
        expect(filter).toContainEqual({ term: { entity_type: 'alias' } });
        expect(must_not).toBeUndefined();
    });
});
