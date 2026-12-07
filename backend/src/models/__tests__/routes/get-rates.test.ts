/**
 * Tests for GET /models/pricing/rates.
 *
 * This endpoint is the reason no other domain needs to own prices. The
 * properties that matter: region is mandatory (a region-less rate is a guess),
 * an unpublished rate is an empty list rather than an error (the caller records
 * PRICING_UNAVAILABLE), and the payload carries the version a fact pins.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';

const getProviderModel = vi.fn();
const listInfraRates = vi.fn();
vi.mock('../../infra/catalog-repository.js', () => ({
    getProviderModel: (...args: unknown[]) => getProviderModel(...args),
    listInfraRates: (...args: unknown[]) => listInfraRates(...args),
}));

/**
 * Infrastructure rates as catalog sync PERSISTS them, fetched from the AWS Price List
 * service code AmazonBedrockAgentCore. The values are the live us-east-1 rates
 * (verified against the published offer file), and the per-1k components are the
 * published per-unit price x 1000 — 0.00025 per Event becomes 0.25 per 1k.
 */
const INFRA_ROWS = [
    {
        dimension: 'agentcore_runtime',
        region: '*',
        values: { per_vcpu_hour: '0.0895', per_gb_hour: '0.00945' },
        currency: 'USD',
        rateVersion: '2026-08-14T00:40:50Z',
        effectiveFrom: '2026-08-14T00:40:50Z',
    },
    ...[
        ['agentcore_memory_events', '0.25'],
        ['agentcore_memory_retrievals', '0.5'],
        ['agentcore_memory_storage', '0.75'],
        ['agentcore_memory_storage_custom', '0.25'],
        ['gateway_invocations', '0.005'],
        ['gateway_search', '0.025'],
        ['gateway_tool_indexing', '0.2'],
    ].map(([dimension, per1k]) => ({
        dimension,
        region: '*',
        values: { per_1k: per1k },
        currency: 'USD',
        rateVersion: '2026-08-14T00:40:50Z',
        effectiveFrom: '2026-08-14T00:40:50Z',
    })),
];

const { getRates } = await import('../../api/routes/get-rates.js');

const ctx = { tenantId: 't-1', userId: 'u-1', correlationId: 'c-1' } as never;

function request(query: Record<string, string>) {
    return { queryStringParameters: query } as never;
}

async function call(query: Record<string, string>) {
    const response = await getRates(request(query), ctx, {} as never);
    return { status: response.statusCode, body: JSON.parse(response.body as string) };
}

beforeEach(() => {
    getProviderModel.mockReset();
    listInfraRates.mockReset();
    listInfraRates.mockResolvedValue(INFRA_ROWS);
});

describe('validation', () => {
    it('requires a region, because rates differ by region', async () => {
        const { status, body } = await call({ dimension: 'model_tokens' });
        expect(status).toBe(400);
        expect(JSON.stringify(body)).toContain('region is required');
    });

    it('requires a dimension', async () => {
        const { status } = await call({ region: 'us-east-1' });
        expect(status).toBe(400);
    });

    it('rejects an unknown dimension and lists the valid ones', async () => {
        const { status, body } = await call({ region: 'us-east-1', dimension: 'vibes' });
        expect(status).toBe(400);
        expect(JSON.stringify(body)).toContain('model_tokens');
        expect(JSON.stringify(body)).toContain('agentcore_runtime');
    });

    it('requires a resourceId for model_tokens', async () => {
        const { status } = await call({ region: 'us-east-1', dimension: 'model_tokens' });
        expect(status).toBe(400);
    });
});

describe('model token rates', () => {
    it('returns the catalog rate with the version a fact pins', async () => {
        getProviderModel.mockResolvedValue({
            region: 'us-east-1',
            pricing: {
                inputPer1kTokens: 0.003,
                outputPer1kTokens: 0.015,
                currency: 'USD',
                effectiveFrom: '2026-08-01T00:00:00Z',
                source: 'operator-override',
                region: 'us-east-1',
            },
        });
        const { status, body } = await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'anthropic.claude-sonnet-4-5-20250929-v1:0',
        });
        expect(status).toBe(200);
        expect(body.data.rates[0]).toMatchObject({
            dimension: 'model_tokens',
            provider: 'bedrock',
            input_per_1k: '0.003',
            output_per_1k: '0.015',
            rate_version: '2026-08-01T00:00:00Z',
            effective_from: '2026-08-01T00:00:00Z',
        });
    });

    it('sends rates as strings so a decimal never passes through a float', async () => {
        getProviderModel.mockResolvedValue({
            pricing: { inputPer1kTokens: 0.000035, outputPer1kTokens: 0, currency: 'USD', region: 'us-east-1' },
        });
        const { body } = await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'amazon.nova-micro-v1:0',
        });
        expect(body.data.rates[0].input_per_1k).toBe('0.000035');
        expect(typeof body.data.rates[0].input_per_1k).toBe('string');
    });

    it('omits an absent output rate rather than publishing it as zero', async () => {
        getProviderModel.mockResolvedValue({
            pricing: { inputPer1kTokens: 0.00002, currency: 'USD', region: 'us-east-1' },
        });
        const { body } = await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'amazon.titan-embed-text-v2:0',
        });
        // An embedding model has no output tokens, so no output component is
        // published. The consumer defaults an absent component to zero, which is the
        // correct amount for a unit the model does not bill on — while a published
        // '0' would assert a rate that does not exist.
        expect(body.data.rates[0].input_per_1k).toBe('0.00002');
        expect(body.data.rates[0].output_per_1k).toBeUndefined();
    });

    it('returns an empty list, not a 404, when no rate is published', async () => {
        // The caller's contract is "no rate published", which it records as
        // PRICING_UNAVAILABLE. A 404 reads as a bad request and invites a retry
        // that can never succeed.
        getProviderModel.mockResolvedValue({ pricing: undefined });
        const { status, body } = await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'some.unlisted-model',
        });
        expect(status).toBe(200);
        expect(body.data.rates).toEqual([]);
    });

    it('returns an empty list for an unknown model', async () => {
        getProviderModel.mockResolvedValue(null);
        const { status, body } = await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'nope',
        });
        expect(status).toBe(200);
        expect(body.data.rates).toEqual([]);
    });

    it('prices an inference-profile id by resolving it to the bare catalog id', async () => {
        // Regression. INFERENCE_PROFILE-only models (Claude 3.5+/4) can only be
        // invoked as `us.anthropic...`, so that is the id a runtime reports having
        // used. The catalog stores the bare foundation-model id, so the direct
        // lookup missed and the answer was "no rate published" — model spend, the
        // largest line in an agent's cost, was recorded PRICING_UNAVAILABLE and
        // priced at zero.
        getProviderModel.mockImplementation((_tenant: string, _provider: string, id: string) =>
            Promise.resolve(
                id === 'anthropic.claude-sonnet-4-5-20250929-v1:0'
                    ? { pricing: { inputPer1kTokens: 3, outputPer1kTokens: 15, currency: 'USD', region: 'us-east-1' } }
                    : null,
            ),
        );

        const { status, body } = await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'us.anthropic.claude-sonnet-4-5-20250929-v1:0',
        });

        expect(status).toBe(200);
        expect(body.data.rates).toHaveLength(1);
        expect(body.data.rates[0].input_per_1k).toBe('3');
        // Echoes the id the caller asked about: the consumer stamps resource_id
        // onto the fact from its own request, so returning the catalog id here
        // would make the rate look like it belonged to a different model.
        expect(body.data.rates[0].resource_id).toBe(
            'us.anthropic.claude-sonnet-4-5-20250929-v1:0',
        );
    });

    it.each(['us.', 'eu.', 'apac.', 'us-gov.'])(
        'resolves the %s profile prefix, not just the us one',
        async (prefix) => {
            getProviderModel.mockImplementation((_t: string, _p: string, id: string) =>
                Promise.resolve(id === 'anthropic.claude' ? { pricing: { inputPer1kTokens: 1, region: 'us-east-1' } } : null),
            );
            const { body } = await call({
                region: 'us-east-1',
                dimension: 'model_tokens',
                resourceId: `${prefix}anthropic.claude`,
            });
            expect(body.data.rates).toHaveLength(1);
        },
    );

    it('prefers a direct catalog hit over the stripped fallback', async () => {
        // If an entry ever exists under the profile id itself, it wins and the
        // fallback is never consulted — otherwise a deliberately profile-specific
        // rate would be silently replaced by the base model's.
        getProviderModel.mockResolvedValue({ pricing: { inputPer1kTokens: 9, region: 'us-east-1' } });
        const { body } = await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'us.anthropic.claude',
        });
        expect(body.data.rates[0].input_per_1k).toBe('9');
        expect(getProviderModel).toHaveBeenCalledTimes(1);
    });

    it('does not make a second lookup for an id with no profile prefix', async () => {
        // The fallback must not double the read volume on the common case.
        getProviderModel.mockResolvedValue(null);
        await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'amazon.titan-embed-text-v2:0',
        });
        expect(getProviderModel).toHaveBeenCalledTimes(1);
    });

    it('does not try to strip a prefix from an inference-profile ARN', async () => {
        // An ARN has no bare model id recoverable by trimming a prefix, so a
        // stripped retry would be a second pointless read.
        getProviderModel.mockResolvedValue(null);
        await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'arn:aws:bedrock:us-east-1:1234:inference-profile/us.anthropic.claude',
        });
        expect(getProviderModel).toHaveBeenCalledTimes(1);
    });
});

describe('region scoping of model rates', () => {
    // The catalog holds ONE rate per model, resolved for one region. This endpoint
    // requires `region` because a region-less rate would be a guess — but it used
    // to return the stored rate whatever region was asked, which made the
    // requirement decorative and could serve one region's price as another's.

    it('serves a rate whose region matches the request', async () => {
        getProviderModel.mockResolvedValue({
            region: 'us-east-1',
            pricing: { inputPer1kTokens: 0.0033, outputPer1kTokens: 0.0165, region: 'us-east-1' },
        });
        const { body } = await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'anthropic.claude-sonnet-4-6',
        });
        expect(body.data.rates).toHaveLength(1);
        expect(body.data.rates[0].region).toBe('us-east-1');
    });

    it('reports no rate when the one it holds belongs to another region', async () => {
        // Regression. Returning the us-east-1 number for an eu-west-1 question is
        // not an approximation, it is a different rate — and a region-scoped
        // override can make them genuinely differ even where AWS publishes one
        // price. Recorded as PRICING_UNAVAILABLE instead, which the UI surfaces.
        getProviderModel.mockResolvedValue({
            region: 'us-east-1',
            pricing: { inputPer1kTokens: 0.0033, outputPer1kTokens: 0.0165, region: 'us-east-1' },
        });
        const { status, body } = await call({
            region: 'eu-west-1',
            dimension: 'model_tokens',
            resourceId: 'anthropic.claude-sonnet-4-6',
        });
        expect(status).toBe(200);
        expect(body.data.rates).toEqual([]);
    });

    it('serves a wildcard rate for any region', async () => {
        // A wildcard override is region-agnostic by construction, so gating it on
        // region would make every curated `region: "*"` entry unusable.
        getProviderModel.mockResolvedValue({
            region: 'us-east-1',
            pricing: { inputPer1kTokens: 0.003, outputPer1kTokens: 0.015, region: '*' },
        });
        const { body } = await call({
            region: 'ap-southeast-2',
            dimension: 'model_tokens',
            resourceId: 'anthropic.claude-3-haiku-20240307-v1:0',
        });
        expect(body.data.rates).toHaveLength(1);
        // Reported as the region asked about, because it applies there too.
        expect(body.data.rates[0].region).toBe('ap-southeast-2');
    });

    it('reports no rate when the stored rate names another region', async () => {
        getProviderModel.mockResolvedValue({
            region: 'us-east-1',
            pricing: { inputPer1kTokens: 0.003, outputPer1kTokens: 0.015, region: 'eu-west-1' },
        });
        const { body } = await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'anthropic.claude-sonnet-4-6',
        });
        // The rate's own region decides; the provider row's region is not consulted.
        expect(body.data.rates).toEqual([]);
    });

    it('honours a non-default provider', async () => {
        getProviderModel.mockResolvedValue({
            pricing: { inputPer1kTokens: 1, outputPer1kTokens: 2, currency: 'USD', region: 'us-east-1' },
        });
        await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'gpt-4o',
            provider: 'openai',
        });
        expect(getProviderModel).toHaveBeenCalledWith('t-1', 'openai', 'gpt-4o');
    });
});

describe('infrastructure rates', () => {
    it('reports no published rate before catalog sync has fetched any', async () => {
        // The state a seed file could not express. An empty table answers "not
        // published", which a consumer records as PRICING_UNAVAILABLE — strictly
        // better than a shipped number nothing can confirm is still current.
        listInfraRates.mockResolvedValue([]);

        const { status, body } = await call({ region: 'us-east-1', dimension: 'agentcore_runtime' });

        expect(status).toBe(200);
        expect(body.data.rates).toEqual([]);
    });

    it('returns the AgentCore runtime rate in per-hour components', async () => {
        const { status, body } = await call({
            region: 'us-east-1',
            dimension: 'agentcore_runtime',
        });
        expect(status).toBe(200);
        expect(body.data.rates[0]).toMatchObject({
            dimension: 'agentcore_runtime',
            region: 'us-east-1',
            provider: 'aws',
            per_vcpu_hour: '0.0895',
            per_gb_hour: '0.00945',
        });
        expect(body.data.rates[0].rate_version).toBeTruthy();
    });

    it.each([
        'agentcore_memory_events',
        'agentcore_memory_retrievals',
        'agentcore_memory_storage',
        'gateway_invocations',
        'gateway_search',
        'gateway_tool_indexing',
    ])('serves the %s unit rate', async (dimension) => {
        const { status, body } = await call({ region: 'us-east-1', dimension });
        expect(status).toBe(200);
        expect(body.data.rates[0].per_1k).toBeTruthy();
        expect(body.data.rates[0].dimension).toBe(dimension);
    });

    it('answers for any region via the wildcard row', async () => {
        // So an agent deployed in a new region is priced rather than unpriced.
        const { body } = await call({ region: 'ap-southeast-2', dimension: 'agentcore_runtime' });
        expect(body.data.rates[0].region).toBe('ap-southeast-2');
        expect(body.data.rates[0].per_vcpu_hour).toBeTruthy();
    });

    it('never reads the model catalog for an infrastructure dimension', async () => {
        await call({ region: 'us-east-1', dimension: 'gateway_invocations' });
        expect(getProviderModel).not.toHaveBeenCalled();
    });
});



describe('a non-finite rate is not a free rate', () => {
    /**
     * `decimalString` renders NaN and Infinity as '0', and the route only tested
     * `inputPer1kTokens !== undefined` — so a NaN or null rate was served as
     * `input_per_1k: '0'`. RatesClient pins whatever it is served onto a cost fact,
     * which recorded the consumption as FREE rather than as PRICING_UNAVAILABLE.
     */
    it.each([
        ['NaN', Number.NaN],
        ['Infinity', Number.POSITIVE_INFINITY],
        ['null', null],
    ])('reports no published rate when the input rate is %s', async (_label, rate) => {
        getProviderModel.mockResolvedValue({
            pricing: { inputPer1kTokens: rate, outputPer1kTokens: 0.001, currency: 'USD', region: 'us-east-1' },
        });
        const { body } = await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'anthropic.claude-sonnet-4-5-20250929-v1:0',
        });
        expect(body.data.rates).toEqual([]);
    });

    it('reports no published rate when a PRESENT output rate is non-finite', async () => {
        getProviderModel.mockResolvedValue({
            pricing: {
                inputPer1kTokens: 0.003,
                outputPer1kTokens: Number.NaN,
                currency: 'USD',
                region: 'us-east-1',
            },
        });
        const { body } = await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'anthropic.claude-sonnet-4-5-20250929-v1:0',
        });
        expect(body.data.rates).toEqual([]);
    });

    it('still serves an embedding model whose output rate is simply absent', async () => {
        // Absent is a real answer — an embedding model has no output tokens. Only a
        // present-but-unusable value refuses the group, so this must not regress.
        getProviderModel.mockResolvedValue({
            pricing: { inputPer1kTokens: 0.00002, currency: 'USD', region: 'us-east-1' },
        });
        const { body } = await call({
            region: 'us-east-1',
            dimension: 'model_tokens',
            resourceId: 'amazon.titan-embed-text-v2:0',
        });
        expect(body.data.rates[0].input_per_1k).toBe('0.00002');
        expect(body.data.rates[0].output_per_1k).toBeUndefined();
    });
});
