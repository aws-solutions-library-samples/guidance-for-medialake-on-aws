/**
 * The tiered invocation read facade.
 *
 * The property under test is the TIER SIGNAL. An empty page from the fast tier is
 * ambiguous — "never ran" versus "ran longer ago than we keep searchable" — and those
 * need opposite next steps from whoever is reading the screen. So the response always
 * says which tier answered and whether the archive could hold more, and the archive is
 * a deliberate second request rather than an automatic fallback that would make every
 * empty page pay Athena latency to confirm a negative.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest';

const searchInvocations = vi.fn();
const readArchive = vi.fn();
const listInvocationsPage = vi.fn();
let archiveConfigured = false;

class ArchiveReaderNotConfiguredError extends Error {
    constructor() {
        super('archive reader function is not configured');
        this.name = 'ArchiveReaderNotConfiguredError';
    }
}

vi.mock('../../infra/invocation-search.js', () => ({
    searchInvocations: (...args: unknown[]) => searchInvocations(...args),
    InvalidInvocationCursorError: class extends Error {
        constructor(reason: string) {
            super(`invalid cursor: ${reason}`);
            this.name = 'InvalidInvocationCursorError';
        }
    },
}));

vi.mock('../../infra/archive-reader.js', () => ({
    readArchive: (...args: unknown[]) => readArchive(...args),
    ArchiveReaderNotConfiguredError,
    archiveReaderConfigured: () => archiveConfigured,
}));

// The hot tier reads the domain's own DynamoDB rows. Mocked here so these tests stay about
// the FACADE — which tier answered and what it reported — rather than about the repository.
vi.mock('../../infra/invocation-repository.js', () => ({
    listInvocationsPage: (...args: unknown[]) => listInvocationsPage(...args),
}));

const { listInvocationHistory: handler } = await import(
    '../../api/routes/list-invocation-history.js'
);
// The route takes path params as a third argument; this route has none.
const listInvocationHistory = (...args: [Parameters<typeof handler>[0], Parameters<typeof handler>[1]]) =>
    handler(args[0], args[1], {});

const ctx = { tenantId: 't-1' } as never;

/**
 * An event for the FAST tier.
 *
 * Explicit rather than relying on the default, which is now `hot`: these tests are about
 * the searchable tier, and a helper that silently depended on the default would start
 * testing a different rung the moment the default moved — which is exactly what happened
 * when the hot rung was added.
 */
function event(query: Record<string, string> = {}) {
    return { queryStringParameters: { tier: 'recent', ...query } } as never;
}

/** An event with nothing specified, for asserting the DEFAULT rung. */
function bareEvent(query: Record<string, string> = {}) {
    return { queryStringParameters: query } as never;
}

function body(result: { body: string }) {
    return JSON.parse(result.body);
}

function page(items: Record<string, unknown>[], overrides: Record<string, unknown> = {}) {
    return {
        items,
        cursor: null,
        total: items.length,
        windowDays: 30,
        ...overrides,
    };
}

beforeEach(() => {
    searchInvocations.mockReset();
    readArchive.mockReset();
});

describe('the tier signal', () => {
    it('reports the recent tier on a populated page', async () => {
        searchInvocations.mockResolvedValue(page([{ invocation_id: 'i-1' }]));
        const parsed = body(await listInvocationHistory(event(), ctx));
        expect(parsed.meta.searchedTier).toBe('recent');
        expect(parsed.data.items).toHaveLength(1);
    });

    it('is present even when the page is full, not only when empty', async () => {
        // A caller forced to infer the tier from whether the list is empty is a
        // caller that will get it wrong.
        searchInvocations.mockResolvedValue(page([{ invocation_id: 'i-1' }]));
        const parsed = body(await listInvocationHistory(event(), ctx));
        expect(parsed.meta).toHaveProperty('searchedTier');
        expect(parsed.meta).toHaveProperty('window');
    });

    it('reports the window it searched', async () => {
        searchInvocations.mockResolvedValue(page([], { windowDays: 90 }));
        const parsed = body(await listInvocationHistory(event(), ctx));
        expect(parsed.meta.window).toBe('90d');
    });

    it('offers a cold query when the recent tier found nothing', async () => {
        // This is what lets the UI say "nothing in the last 30 days — searching
        // long-term storage…" instead of the flat, wrong "no invocations".
        searchInvocations.mockResolvedValue(page([]));
        const parsed = body(await listInvocationHistory(event(), ctx));
        expect(parsed.meta.coldQueryAvailable).toBe(true);
    });

    it('does not offer a cold query when the recent tier answered', async () => {
        // Offering it unconditionally would send users to a slow query that finds
        // nothing new.
        searchInvocations.mockResolvedValue(page([{ invocation_id: 'i-1' }]));
        const parsed = body(await listInvocationHistory(event(), ctx));
        expect(parsed.meta.coldQueryAvailable).toBe(false);
    });

    it('carries the total so a count can be shown honestly', async () => {
        searchInvocations.mockResolvedValue(page([{ invocation_id: 'i-1' }], { total: 4210 }));
        const parsed = body(await listInvocationHistory(event(), ctx));
        expect(parsed.meta.total).toBe(4210);
    });
});

describe('the archive tier is opt-in', () => {
    it('defaults to the recent tier', async () => {
        searchInvocations.mockResolvedValue(page([]));
        await listInvocationHistory(event(), ctx);
        expect(searchInvocations).toHaveBeenCalledTimes(1);
    });

    it('never queries the archive implicitly on an empty page', async () => {
        // The whole point of the signal: the common case must not pay Athena
        // latency to confirm a negative.
        searchInvocations.mockResolvedValue(page([]));
        const parsed = body(await listInvocationHistory(event(), ctx));
        expect(parsed.meta.searchedTier).toBe('recent');
    });

    it('rejects an unknown tier', async () => {
        const result = await listInvocationHistory(event({ tier: 'lukewarm' }), ctx);
        expect(result.statusCode).toBe(400);
        expect(searchInvocations).not.toHaveBeenCalled();
    });
});

describe('the archive tier', () => {
    it('reads the export and reports the archive tier', async () => {
        readArchive.mockResolvedValue({
            items: [{ invocationId: 'i-old' }],
            searchedTier: 'archive',
            nextCursor: null,
        });
        const parsed = body(await listInvocationHistory(event({ tier: 'archive' }), ctx));
        expect(parsed.meta.searchedTier).toBe('archive');
        expect(parsed.data.items).toHaveLength(1);
        // The recent tier is not consulted: the caller asked for the archive.
        expect(searchInvocations).not.toHaveBeenCalled();
    });

    it('passes the filters and tenant through', async () => {
        readArchive.mockResolvedValue({ items: [], searchedTier: 'archive', nextCursor: null });
        await listInvocationHistory(
            event({ tier: 'archive', modelId: 'm-1', status: 'FAILED', since: '2026-01-01' }),
            ctx,
        );
        const query = readArchive.mock.calls[0][0];
        expect(query.tenantId).toBe('t-1');
        expect(query.modelId).toBe('m-1');
        expect(query.status).toBe('FAILED');
        expect(query.since).toBe('2026-01-01');
    });

    it('offers no further cold query, because this IS the cold query', async () => {
        readArchive.mockResolvedValue({ items: [], searchedTier: 'archive', nextCursor: null });
        const parsed = body(await listInvocationHistory(event({ tier: 'archive' }), ctx));
        expect(parsed.meta.coldQueryAvailable).toBe(false);
        expect(parsed.meta.window).toBe('all');
    });

    it('returns no cursor, since Athena has no stable resume token', async () => {
        // Emulating one with OFFSET would re-scan everything before it, so a caller
        // who needs more narrows the window instead.
        readArchive.mockResolvedValue({ items: [], searchedTier: 'archive', nextCursor: null });
        const parsed = body(await listInvocationHistory(event({ tier: 'archive' }), ctx));
        expect(parsed.data.pagination.nextCursor).toBeNull();
    });

    it('answers 501 when the environment has no archive tier', async () => {
        // Honest about the environment rather than returning an empty page, which
        // would claim the history does not exist.
        readArchive.mockRejectedValue(new ArchiveReaderNotConfiguredError());
        const result = await listInvocationHistory(event({ tier: 'archive' }), ctx);
        expect(result.statusCode).toBe(501);
    });

    it('propagates a real archive failure rather than reporting it as empty', async () => {
        readArchive.mockRejectedValue(new Error('athena said no'));
        await expect(
            listInvocationHistory(event({ tier: 'archive' }), ctx),
        ).rejects.toThrow('athena said no');
    });
});

describe('filters reach the fast tier', () => {
    it('passes the model as the scope', async () => {
        searchInvocations.mockResolvedValue(page([]));
        await listInvocationHistory(event({ modelId: 'claude-sonnet-4-5' }), ctx);
        expect(searchInvocations.mock.calls[0][1].scopeId).toBe('claude-sonnet-4-5');
    });

    it('passes status and the time range', async () => {
        searchInvocations.mockResolvedValue(page([]));
        await listInvocationHistory(
            event({ status: 'FAILED', since: '2026-08-01T00:00:00Z', until: '2026-08-29T00:00:00Z' }),
            ctx,
        );
        const options = searchInvocations.mock.calls[0][1];
        expect(options.status).toBe('FAILED');
        expect(options.since).toBe('2026-08-01T00:00:00Z');
        expect(options.until).toBe('2026-08-29T00:00:00Z');
    });

    it('scopes every query to the caller tenant', async () => {
        searchInvocations.mockResolvedValue(page([]));
        await listInvocationHistory(event(), ctx);
        expect(searchInvocations.mock.calls[0][0]).toBe('t-1');
    });
});

describe('limit validation', () => {
    it('defaults to 50', async () => {
        searchInvocations.mockResolvedValue(page([]));
        await listInvocationHistory(event(), ctx);
        expect(searchInvocations.mock.calls[0][1].pageSize).toBe(50);
    });

    it('rejects rather than clamping an out-of-range limit', async () => {
        // A caller that asked for 500 and silently got 200 would read the short page
        // as "there are only 200 records".
        const result = await listInvocationHistory(event({ limit: '500' }), ctx);
        expect(result.statusCode).toBe(400);
        expect(searchInvocations).not.toHaveBeenCalled();
    });

    it('rejects a non-integer limit', async () => {
        const result = await listInvocationHistory(event({ limit: 'lots' }), ctx);
        expect(result.statusCode).toBe(400);
    });
});

describe('failures are not disguised as empty pages', () => {
    it('propagates a search failure rather than returning nothing found', async () => {
        // An empty page MEANS "look in the archive" here, so swallowing an outage
        // would actively mislead rather than merely hide.
        searchInvocations.mockRejectedValue(new Error('cluster unavailable'));
        await expect(listInvocationHistory(event(), ctx)).rejects.toThrow('cluster unavailable');
    });
});

describe('the hot tier', () => {
    beforeEach(() => {
        listInvocationsPage.mockReset().mockResolvedValue({
            items: [{ invocationId: 'inv-1' }],
            cursor: 'next-page',
        });
        archiveConfigured = false;
    });

    it('is the default rung', async () => {
        // Read-your-write is why it exists: the searchable tier refreshes every 5s, and a
        // list that omitted the call you just watched happen reads as a bug however fast
        // it is.
        const response = await listInvocationHistory(bareEvent(), ctx);
        expect(JSON.parse(response.body).meta.searchedTier).toBe('hot');
        expect(listInvocationsPage).toHaveBeenCalled();
    });

    it('does not touch the searchable tier', async () => {
        await listInvocationHistory(bareEvent(), ctx);
        expect(searchInvocations).not.toHaveBeenCalled();
    });

    it('is cursor-paginated, unlike the deeper rungs', async () => {
        // This index IS ordered, so a resume token is stable and cheap — which is not true
        // of OpenSearch deep paging, and Athena has no resume token at all.
        const response = await listInvocationHistory(bareEvent(), ctx);
        expect(JSON.parse(response.body).data.pagination.nextCursor).toBe('next-page');
    });

    it('scopes the read to the caller tenant', async () => {
        await listInvocationHistory(bareEvent(), ctx);
        expect(listInvocationsPage.mock.calls[0][0]).toBe('t-1');
    });

    it('advertises the searchable tier as a next step', async () => {
        const meta = JSON.parse((await listInvocationHistory(bareEvent(), ctx)).body).meta;
        expect(meta.recentQueryAvailable).toBe(true);
    });

    it('does not advertise an archive with no reader wired', async () => {
        // Advertising a tier that errors is worse than not offering it.
        const meta = JSON.parse((await listInvocationHistory(bareEvent(), ctx)).body).meta;
        expect(meta.coldQueryAvailable).toBe(false);
    });

    it('advertises the archive once a reader is wired', async () => {
        archiveConfigured = true;
        const meta = JSON.parse((await listInvocationHistory(bareEvent(), ctx)).body).meta;
        expect(meta.coldQueryAvailable).toBe(true);
    });

    it('still validates the limit', async () => {
        const response = await listInvocationHistory(bareEvent({ limit: '500' }), ctx);
        expect(response.statusCode).toBe(400);
    });
});

describe('every tier returns the same priced row', () => {
    // The grid renders one row type. Passing each tier's storage shape through meant the
    // per-row cost read `totalCost` from rows that only had `cost.totalCost` (hot) or
    // `cost.total_cost` (recent, archive), and every invocation showed as unpriced.
    const ROW_KEYS = [
        'invocationId',
        'modelId',
        'provider',
        'providerModelId',
        'status',
        'usage',
        'totalCost',
        'currency',
        'latencyMs',
        'executedAt',
    ];

    const conformed = {
        invocation_id: 'i-1',
        scope_id: 'bedrock/amazon.nova-2-lite-v1:0',
        status: 'SUCCEEDED',
        started_at: '2026-10-14T10:00:00.000+00:00',
        completed_at: '2026-10-14T10:00:01.500+00:00',
        duration_ms: 1500,
        source_service: 'pipeline-node',
        usage: { input_tokens: 5612, output_tokens: 768 },
        cost: { total_cost: '0.00377196', currency: 'USD', status: 'PRICED' },
        attributes: {
            provider: 'bedrock',
            providerModelId: 'amazon.nova-2-lite-v1:0',
            pricingSource: 'aws-price-list',
        },
    };

    function expectPriced(row: Record<string, unknown>) {
        for (const key of ROW_KEYS) expect(row).toHaveProperty(key);
        expect(row.modelId).toBe('bedrock/amazon.nova-2-lite-v1:0');
        expect(row.providerModelId).toBe('amazon.nova-2-lite-v1:0');
        expect(row.totalCost).toBeCloseTo(0.00377196, 10);
        expect(row.currency).toBe('USD');
        expect(row.usage).toEqual({ inputTokens: 5612, outputTokens: 768 });
        expect(row.status).toBe('SUCCEEDED');
    }

    it('flattens the hot record', async () => {
        listInvocationsPage.mockReset().mockResolvedValue({
            items: [
                {
                    invocationId: 'i-1',
                    logicalModelId: 'bedrock/amazon.nova-2-lite-v1:0',
                    provider: 'bedrock',
                    providerModelId: 'amazon.nova-2-lite-v1:0',
                    status: 'success',
                    usage: { inputTokens: 5612, outputTokens: 768 },
                    cost: { totalCost: 0.00377196, currency: 'USD', pricingSource: 'aws-price-list' },
                    latencyMs: 1500,
                    executedAt: '2026-10-14T10:00:01.500+00:00',
                },
            ],
            cursor: null,
        });
        const row = body(await listInvocationHistory(bareEvent(), ctx)).data.items[0];
        expectPriced(row);
        expect(row.pricingSource).toBe('aws-price-list');
    });

    it('maps the index document', async () => {
        searchInvocations.mockResolvedValue(page([conformed]));
        const row = body(await listInvocationHistory(event(), ctx)).data.items[0];
        expectPriced(row);
        expect(row.executedAt).toBe(conformed.completed_at);
        expect(row.latencyMs).toBe(1500);
    });

    it('maps the archive item', async () => {
        archiveConfigured = true;
        readArchive.mockResolvedValue({
            searchedTier: 'archive',
            items: [
                {
                    invocationId: 'i-1',
                    modelId: conformed.scope_id,
                    status: 'SUCCEEDED',
                    startedAt: conformed.started_at,
                    completedAt: conformed.completed_at,
                    durationMs: 1500,
                    usage: conformed.usage,
                    cost: conformed.cost,
                    attributes: conformed.attributes,
                },
            ],
        });
        const row = body(await listInvocationHistory(event({ tier: 'archive' }), ctx)).data
            .items[0];
        expectPriced(row);
    });

    it('reports an unpriced row with its reason rather than as free', async () => {
        searchInvocations.mockResolvedValue(
            page([{ ...conformed, cost: { currency: 'USD', status: 'PRICING_UNAVAILABLE' } }]),
        );
        const row = body(await listInvocationHistory(event(), ctx)).data.items[0];
        expect(row.totalCost).toBeNull();
        expect(row.unpricedReason).toBe('PRICING_UNAVAILABLE');
    });
});
