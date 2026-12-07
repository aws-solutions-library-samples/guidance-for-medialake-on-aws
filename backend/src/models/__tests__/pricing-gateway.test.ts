/**
 * Tests for the AWS Price List adapter.
 *
 * This file exists because the adapter had none, and the gap was expensive: it
 * queried only the `AmazonBedrock` service code, which stops at Claude 3, and
 * concluded in its own docstring that the API "does not expose Anthropic Claude
 * output rates". Every current model is published under
 * `AmazonBedrockFoundationModels` instead, so no modern model ever received a
 * price list rate — each one silently depended on a hand-maintained curated
 * override, and a model missing from that file was recorded PRICING_UNAVAILABLE
 * and billed as zero.
 *
 * The properties pinned here are the ones whose failure is silent: which service
 * codes are asked, that the model is read from `servicename`, that regional beats
 * global (they differ by 10% on Claude 4.5+), that cache/batch/reserved
 * usagetypes are not mistaken for plain tokens, and that one catalog failing does
 * not take the other down.
 *
 */

import { readFileSync } from 'node:fs';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import type { ProviderRate } from '../domain/pricing.js';

vi.mock('@aws-sdk/credential-provider-node', () => ({
    defaultProvider: () => async () => ({
        accessKeyId: 'AKIA',
        secretAccessKey: 'secret',
    }),
}));

vi.mock('@smithy/signature-v4', () => ({
    SignatureV4: class {
        async sign(request: unknown) {
            return request;
        }
    },
}));

const { fetchBedrockPriceList, legacySlug } = await import('../infra/pricing-gateway.js');

/** A Marketplace product, as `AmazonBedrockFoundationModels` returns it. */
function marketplaceProduct(
    servicename: string,
    usagetype: string,
    usd: string,
    unit = '1M tokens',
): string {
    return JSON.stringify({
        product: {
            attributes: { servicename, usagetype, regionCode: 'us-east-1' },
        },
        terms: {
            OnDemand: {
                t1: {
                    effectiveDate: '2026-07-01T00:00:00Z',
                    priceDimensions: { d1: { unit, pricePerUnit: { USD: usd } } },
                },
            },
        },
    });
}

/** A legacy product, as `AmazonBedrock` returns it (model inside usagetype). */
function legacyProduct(usagetype: string, usd: string, unit = '1K tokens'): string {
    return JSON.stringify({
        product: { attributes: { usagetype, regionCode: 'us-east-1' } },
        terms: {
            OnDemand: {
                t1: {
                    effectiveDate: '2024-01-01T00:00:00Z',
                    priceDimensions: { d1: { unit, pricePerUnit: { USD: usd } } },
                },
            },
        },
    });
}

/** Serve a different PriceList per service code, and record what was asked. */
function mockPriceList(byServiceCode: Record<string, string[]>) {
    const asked: string[] = [];
    const fetchMock = vi.fn(async (_url: string, init: { body: string }) => {
        const { ServiceCode } = JSON.parse(init.body) as { ServiceCode: string };
        asked.push(ServiceCode);
        return {
            ok: true,
            status: 200,
            statusText: 'OK',
            json: async () => ({ PriceList: byServiceCode[ServiceCode] ?? [] }),
        };
    });
    vi.stubGlobal('fetch', fetchMock);
    return { asked, fetchMock };
}

beforeEach(() => {
    vi.restoreAllMocks();
});

afterEach(() => {
    vi.unstubAllGlobals();
});

describe('which catalogs are consulted', () => {
    it('asks both service codes, because Bedrock pricing is published in two places', async () => {
        // The whole bug in one assertion: querying only AmazonBedrock finds
        // nothing newer than Claude 3.
        const { asked } = mockPriceList({});
        await fetchBedrockPriceList('us-east-1');
        expect(asked).toContain('AmazonBedrock');
        expect(asked).toContain('AmazonBedrockFoundationModels');
    });
});

describe('marketplace rates', () => {
    it('identifies the model from servicename, not usagetype', async () => {
        // Marketplace usagetypes are generic (USE1_InputTokenCount-Units), so a
        // usagetype-only parser sees no model at all.
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount-Units',
                    '3.30',
                ),
                marketplaceProduct(
                    'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_OutputTokenCount-Units',
                    '16.50',
                ),
            ],
        });

        const rates = await fetchBedrockPriceList('us-east-1');

        // Same keyspace as pricingSlug('anthropic.claude-sonnet-4-6').
        expect(rates.claudesonnet46).toEqual({
            rates: { inputPer1kTokens: 0.0033, outputPer1kTokens: 0.0165 },
            effectiveDate: '2026-07-01T00:00:00Z',
        });
    });

    it('converts a per-1M price to per-1K', async () => {
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    'Nova Pro (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount-Units',
                    '1000',
                ),
                marketplaceProduct(
                    'Nova Pro (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_OutputTokenCount-Units',
                    '2000',
                ),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.novapro.rates).toEqual(
            expect.objectContaining({ inputPer1kTokens: 1, outputPer1kTokens: 2 }),
        );
    });

    it('prices Pegasus 1.5 from its lowercase usagetypes, regional before global', async () => {
        // The real us-east-1 listing (2026-10-09): Pegasus 1.5 spells its output
        // usagetype `outputTokenCount` (1.2 spells it `OutputTokenCount`), and publishes
        // its per-second rate twice, regional and `_Global`. Here the global copies are
        // made to differ and arrive LAST, which is what made the stored rate depend on
        // page order before the global scope was filed apart.
        const name = 'TwelveLabs Pegasus 1.5 (Amazon Bedrock Edition)';
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(name, 'USE1-MP:USE1_inputVideoSecond-Units', '0.00049', 'seconds'),
                marketplaceProduct(name, 'USE1-MP:USE1_outputTokenCount-Units', '7.50'),
                marketplaceProduct(name, 'USE1-MP:USE1_inputVideoSecond_Global-Units', '0.00045', 'seconds'),
                marketplaceProduct(name, 'USE1-MP:USE1_outputTokenCount_Global-Units', '7.00'),
            ],
        });

        const rates = await fetchBedrockPriceList('us-east-1');
        // Same keyspace as pricingSlug('twelvelabs.pegasus-1-5-v1:0').
        expect(rates.pegasus15.rates.perVideoSecond).toBe(0.00049);
        expect(rates.pegasus15.rates.outputPer1kTokens).toBe(0.0075);
    });

    it('uses a global-only non-token rate when no regional one is published', async () => {
        const name = 'TwelveLabs Pegasus 1.5 (Amazon Bedrock Edition)';
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(name, 'USE1-MP:USE1_inputVideoSecond_Global-Units', '0.00049', 'seconds'),
                marketplaceProduct(name, 'USE1-MP:USE1_outputTokenCount_Global-Units', '7.50'),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.pegasus15.rates.perVideoSecond).toBe(0.00049);
        expect(rates.pegasus15.rates.outputPer1kTokens).toBe(0.0075);
    });

    it('prefers the regional rate over the global one', async () => {
        // Claude 4.5+ is 3.30/16.50 regional against 3.00/15.00 global, and
        // toBedrockInvocationId invokes these through a regional inference
        // profile (us.anthropic...). Taking global would understate every call
        // by 10%.
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount_Global-Units',
                    '3.00',
                ),
                marketplaceProduct(
                    'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_OutputTokenCount_Global-Units',
                    '15.00',
                ),
                marketplaceProduct(
                    'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount-Units',
                    '3.30',
                ),
                marketplaceProduct(
                    'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_OutputTokenCount-Units',
                    '16.50',
                ),
            ],
        });

        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.claudesonnet46.rates.inputPer1kTokens).toBe(0.0033);
        expect(rates.claudesonnet46.rates.outputPer1kTokens).toBe(0.0165);
    });

    it('does not depend on the order the variants arrive in', async () => {
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount-Units',
                    '3.30',
                ),
                marketplaceProduct(
                    'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_OutputTokenCount-Units',
                    '16.50',
                ),
                marketplaceProduct(
                    'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount_Global-Units',
                    '3.00',
                ),
                marketplaceProduct(
                    'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_OutputTokenCount_Global-Units',
                    '15.00',
                ),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.claudesonnet46.rates.inputPer1kTokens).toBe(0.0033);
    });

    it('falls back to global when no regional rate is published', async () => {
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    'Some Model (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount_Global-Units',
                    '1.00',
                ),
                marketplaceProduct(
                    'Some Model (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_OutputTokenCount_Global-Units',
                    '2.00',
                ),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.somemodel.rates).toEqual(
            expect.objectContaining({
                inputPer1kTokens: 0.001,
                outputPer1kTokens: 0.002,
            }),
        );
    });

    it('never pairs a regional input with a global output', async () => {
        // That combination is a price that does not exist. A half-published model
        // must yield no rate rather than a blended one.
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    'Half Model (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount-Units',
                    '3.30',
                ),
                marketplaceProduct(
                    'Half Model (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_OutputTokenCount_Global-Units',
                    '15.00',
                ),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.halfmodel).toBeUndefined();
    });

    it('keeps an input-only rate when no output is published anywhere', async () => {
        // An embedding or rerank model produces no completion for AWS to charge for,
        // so a lone input price is a WHOLE rate rather than half a pair. Requiring
        // the pair here left every Marketplace-listed embedding model unpriced.
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    'Input Only (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount-Units',
                    '3.30',
                ),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.inputonly?.rates.inputPer1kTokens).toBeCloseTo(0.0033, 10);
        expect(rates.inputonly?.rates.outputPer1kTokens).toBeUndefined();
    });

    it('refuses an output-only rate', async () => {
        // A model that bills completions certainly bills prompts, so a missing input
        // side is a real gap rather than a model without one.
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    'Output Only (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_OutputTokenCount-Units',
                    '15.00',
                ),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.outputonly?.rates.outputPer1kTokens).toBeUndefined();
    });
});

describe('usagetypes that must not be mistaken for plain tokens', () => {
    it.each([
        ['USE1-MP:USE1_CacheReadInputTokenCount-Units', 'cacheReadPer1kTokens'],
        ['USE1-MP:USE1_CacheWriteInputTokenCount-Units', 'cacheWritePer1kTokens'],
        // A 1h write is the ONLY write published here, so it is the model's cache
        // write rate. Beside a default-TTL write it would lose; see the TTL tests.
        ['USE1-MP:USE1_CacheWrite1hInputTokenCount-Units', 'cacheWritePer1kTokens'],
    ])('files %s as %s, at its own rate', async (usagetype, field) => {
        // CacheReadInputTokenCount-Units also ENDS IN InputTokenCount-Units, so a
        // suffix match would price a cache read (0.33) as a full input token (3.30).
        // It is filed under its OWN rate field instead of being dropped: this service
        // writes Bedrock cache points itself, so discarding the rate meant every
        // cached prompt was priced as though it had none.
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct('Trap Model (Amazon Bedrock Edition)', usagetype, '0.33'),
                marketplaceProduct(
                    'Trap Model (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_OutputTokenCount-Units',
                    '16.50',
                ),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');

        expect(rates.trapmodel.rates[field as 'cacheReadPer1kTokens']).toBeCloseTo(0.00033, 8);
        // Never as a plain input token, which is the 10x error the whole-segment
        // match exists to prevent.
        expect(rates.trapmodel.rates.inputPer1kTokens).toBeUndefined();
    });

    it.each([
        ['USE1-MP:USE1_InputTokenCount_Batch-Units', 'inputPer1kTokens'],
        ['USE1-MP:USE1_OutputTokenCount_Batch-Units', 'outputPer1kTokens'],
    ])('files %s under the batch rate table', async (usagetype, field) => {
        // Batch is the same tokens at half the on-demand rate, so it is a rate TABLE
        // rather than a rate: pricing a batch job from the on-demand table reports
        // double the truth, and dropping it (as this did) reports none at all.
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct('Batch Model (Amazon Bedrock Edition)', usagetype, '1.65'),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');

        expect(rates.batchmodel.variants?.batch[field as 'inputPer1kTokens']).toBeCloseTo(
            0.00165,
            8,
        );
        // The on-demand table must not inherit the discounted rate.
        expect(rates.batchmodel.rates[field as 'inputPer1kTokens']).toBeUndefined();
    });

    it.each([
        ['USE1-MP:USE1_Reserved_1Month_InputTPM_Geo-Units', 'reserved throughput'],
        ['USE1-MP:USE1_Provisioned_ModelUnits-Units', 'provisioned throughput'],
    ])('ignores %s (%s)', async (usagetype) => {
        // Not a per-invocation cost at all: it bills whether or not anything is
        // invoked, so folding it into an invocation's rate would misattribute it.
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct('Reserved Model (Amazon Bedrock Edition)', usagetype, '0.33'),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');

        expect(rates.reservedmodel).toBeUndefined();
    });
});

describe('the newer Marketplace dimension names', () => {
    // Claude Sonnet 5 and later are listed as `input_tokens_standard-Units` /
    // `input_tokens_global_standard-Units` rather than `InputTokenCount-Units` /
    // `InputTokenCount_Global-Units`. The exact-name match for the token pair knew
    // only the older spelling, so both prices fell through to the generic path and
    // the stored input rate was whichever arrived last. Claude Sonnet 5.5 synced at
    // the global $2.00 instead of the regional $2.20.
    const sonnet55 = 'Claude Sonnet 5.5 (Amazon Bedrock Edition)';

    it.each([
        ['global first', ['global', 'regional']],
        ['regional first', ['regional', 'global']],
    ])('prices the regional pair whichever arrives first (%s)', async (_label, order) => {
        const rows: Record<string, string[]> = {
            regional: [
                marketplaceProduct(sonnet55, 'USE1-MP:USE1_input_tokens_standard-Units', '2.20'),
                marketplaceProduct(sonnet55, 'USE1-MP:USE1_output_tokens_standard-Units', '11.00'),
            ],
            global: [
                marketplaceProduct(
                    sonnet55,
                    'USE1-MP:USE1_input_tokens_global_standard-Units',
                    '2.00',
                ),
                marketplaceProduct(
                    sonnet55,
                    'USE1-MP:USE1_output_tokens_global_standard-Units',
                    '10.00',
                ),
            ],
        };
        mockPriceList({ AmazonBedrockFoundationModels: order.flatMap((key) => rows[key]) });

        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.claudesonnet55.rates.inputPer1kTokens).toBe(0.0022);
        expect(rates.claudesonnet55.rates.outputPer1kTokens).toBe(0.011);
    });

    it('files the newer batch spelling under the batch table, regional over global', async () => {
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    sonnet55,
                    'USE1-MP:USE1_input_tokens_global_batch-Units',
                    '1.00',
                ),
                marketplaceProduct(sonnet55, 'USE1-MP:USE1_input_tokens_batch-Units', '1.10'),
                marketplaceProduct(sonnet55, 'USE1-MP:USE1_input_tokens_standard-Units', '2.20'),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.claudesonnet55.variants?.batch.inputPer1kTokens).toBe(0.0011);
        expect(rates.claudesonnet55.rates.inputPer1kTokens).toBe(0.0022);
    });

    it('does not read the older global batch spelling as regional', async () => {
        // `_Global_Batch-Units` does not END in `_Global-Units`, which is all the
        // previous scope check looked for, so the global batch rate overwrote the
        // regional one.
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    'Claude Sonnet 4.5 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount_Batch-Units',
                    '1.65',
                ),
                marketplaceProduct(
                    'Claude Sonnet 4.5 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount_Global_Batch-Units',
                    '1.50',
                ),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.claudesonnet45.variants?.batch.inputPer1kTokens).toBe(0.00165);
    });

    it('skips a long-context price rather than filing it as the base rate', async () => {
        mockPriceList({
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    'Claude Haiku 5.5 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_input_tokens_long_ctx_standard-Units',
                    '0.55',
                ),
                marketplaceProduct(
                    'Claude Haiku 5.5 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_output_tokens_long_ctx_standard-Units',
                    '2.75',
                ),
                marketplaceProduct(
                    'Claude Haiku 5.5 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_input_tokens_standard-Units',
                    '0.11',
                ),
                marketplaceProduct(
                    'Claude Haiku 5.5 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_output_tokens_standard-Units',
                    '0.55',
                ),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.claudehaiku55.rates).toEqual({
            inputPer1kTokens: 0.00011,
            outputPer1kTokens: 0.00055,
        });
    });
});

describe('cache rates', () => {
    const sonnet55 = 'Claude Sonnet 5.5 (Amazon Bedrock Edition)';

    it.each([
        ['global first', ['global', 'regional']],
        ['regional first', ['regional', 'global']],
    ])('prefers the regional cache read over the global one (%s)', async (_label, order) => {
        // The regional/global rule used to apply to the plain token pair only; a
        // global cache read overwrote the regional one when it arrived last.
        const rows: Record<string, string> = {
            regional: marketplaceProduct(
                sonnet55,
                'USE1-MP:USE1_cache_read_tokens_standard-Units',
                '0.11',
            ),
            global: marketplaceProduct(
                sonnet55,
                'USE1-MP:USE1_cache_read_tokens_global_standard-Units',
                '0.10',
            ),
        };
        mockPriceList({ AmazonBedrockFoundationModels: order.map((key) => rows[key]) });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.claudesonnet55.rates.cacheReadPer1kTokens).toBe(0.00011);
    });

    it.each([
        [
            'the newer spelling',
            'USE1-MP:USE1_cache_write_tokens_standard-Units',
            'USE1-MP:USE1_cache_write_tokens_1h_standard-Units',
        ],
        [
            'the older spelling',
            'USE1-MP:USE1_CacheWriteInputTokenCount-Units',
            'USE1-MP:USE1_CacheWrite1hInputTokenCount-Units',
        ],
    ])(
        'prices a cache write at the default TTL, not the 1h one (%s)',
        async (_label, defaultTtl, oneHour) => {
            // Sonnet 5.5 synced at $4.40 per 1M (the 1h write) instead of $2.75: both
            // spellings contain "cache write", so both landed in cacheWritePer1kTokens.
            mockPriceList({
                AmazonBedrockFoundationModels: [
                    marketplaceProduct(sonnet55, oneHour, '4.40'),
                    marketplaceProduct(sonnet55, defaultTtl, '2.75'),
                    marketplaceProduct(sonnet55, 'USE1-MP:USE1_output_tokens_standard-Units', '11'),
                ],
            });
            const rates = await fetchBedrockPriceList('us-east-1');
            expect(rates.claudesonnet55.rates.cacheWritePer1kTokens).toBe(0.00275);
        },
    );

    it('still takes a longer TTL when it is the only cache write published', async () => {
        // Kimi K3 lists 30-minute writes and nothing shorter: that IS its cache write.
        mockPriceList({
            AmazonBedrock: [
                legacyProduct('USE1-moonshotai.kimi-k3-mantle-input-tokens-standard', '0.0033'),
                legacyProduct('USE1-moonshotai.kimi-k3-mantle-output-tokens-standard', '0.0165'),
                legacyProduct(
                    'USE1-moonshotai.kimi-k3-mantle-cache-write-tokens-30m-standard',
                    '0.0041',
                ),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.kimik3.rates.cacheWritePer1kTokens).toBe(0.0041);
    });

    it('prefers the regional default-TTL write over a global one at any TTL', async () => {
        const writes: Array<[string, string]> = [
            ['USE1-MP:USE1_cache_write_tokens_1h_global_standard-Units', '4.00'],
            ['USE1-MP:USE1_cache_write_tokens_global_standard-Units', '2.50'],
            ['USE1-MP:USE1_cache_write_tokens_1h_standard-Units', '4.40'],
            ['USE1-MP:USE1_cache_write_tokens_standard-Units', '2.75'],
        ];
        mockPriceList({
            AmazonBedrockFoundationModels: writes.map(([usagetype, usd]) =>
                marketplaceProduct(sonnet55, usagetype, usd),
            ),
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.claudesonnet55.rates.cacheWritePer1kTokens).toBe(0.00275);
    });
});

describe('the legacy catalog also publishes global rates', () => {
    // Nova 2 Lite lists `-input-tokens` beside `-input-tokens-cross-region-global`
    // ($0.33 against $0.30 per 1M). The legacy pass had no scope at all, so the
    // stored rate was whichever came last.
    it.each([
        ['global first', ['global', 'regional']],
        ['regional first', ['regional', 'global']],
    ])('prefers the regional rate (%s)', async (_label, order) => {
        const rows: Record<string, string[]> = {
            regional: [
                legacyProduct('USE1-Nova2.0Lite-input-tokens', '0.00033'),
                legacyProduct('USE1-Nova2.0Lite-output-tokens', '0.00275'),
                legacyProduct('USE1-Nova2.0Lite-cache-read-input-token-count', '0.0000825'),
            ],
            global: [
                legacyProduct('USE1-Nova2.0Lite-input-tokens-cross-region-global', '0.0003'),
                legacyProduct('USE1-Nova2.0Lite-output-tokens-cross-region-global', '0.0025'),
                legacyProduct(
                    'USE1-Nova2.0Lite-cache-read-input-token-count-cross-region-global',
                    '0.000075',
                ),
            ],
        };
        mockPriceList({ AmazonBedrock: order.flatMap((key) => rows[key]) });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.nova2lite.rates).toEqual({
            inputPer1kTokens: 0.00033,
            outputPer1kTokens: 0.00275,
            cacheReadPer1kTokens: 0.0000825,
        });
    });

    it('keeps the global batch rate out of the regional batch table', async () => {
        mockPriceList({
            AmazonBedrock: [
                legacyProduct('USE1-Nova2.0Lite-input-tokens-cross-region-global-batch', '0.00015'),
                legacyProduct('USE1-Nova2.0Lite-input-tokens-batch', '0.000165'),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.nova2lite.variants?.batch.inputPer1kTokens).toBe(0.000165);
    });

    it('falls back to the global rate when no regional one is published', async () => {
        mockPriceList({
            AmazonBedrock: [
                legacyProduct('USE1-Nova2.0Lite-input-tokens-cross-region-global', '0.0003'),
                legacyProduct('USE1-Nova2.0Lite-output-tokens-cross-region-global', '0.0025'),
            ],
        });
        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.nova2lite.rates.inputPer1kTokens).toBe(0.0003);
    });
});

describe('against the Price List as published (us-east-1, 2026-11)', () => {
    // Real rows, trimmed to the token dimensions of the models that showed the
    // problem: every price below is the one the AWS console documents for the
    // regional inference profile at the default cache TTL.
    const fixture = JSON.parse(
        readFileSync(
            new URL('./fixtures/bedrock-price-list-2026-11.json', import.meta.url),
            'utf8',
        ),
    ) as Record<string, object[]>;

    async function ratesFromFixture(): Promise<Record<string, ProviderRate>> {
        mockPriceList(
            Object.fromEntries(
                Object.entries(fixture).map(([code, products]) => [
                    code,
                    products.map((product) => JSON.stringify(product)),
                ]),
            ),
        );
        return fetchBedrockPriceList('us-east-1');
    }

    it('prices Claude Sonnet 5.5 at its regional, default-TTL rates', async () => {
        const rates = await ratesFromFixture();
        expect(rates.claudesonnet55.rates).toEqual({
            inputPer1kTokens: 0.0022,
            outputPer1kTokens: 0.011,
            cacheReadPer1kTokens: 0.00011,
            cacheWritePer1kTokens: 0.00275,
        });
    });

    it('prices Claude Sonnet 4.5 at its regional, default-TTL rates', async () => {
        const rates = await ratesFromFixture();
        expect(rates.claudesonnet45.rates).toEqual({
            inputPer1kTokens: 0.0033,
            outputPer1kTokens: 0.0165,
            cacheReadPer1kTokens: 0.00033,
            cacheWritePer1kTokens: 0.004125,
        });
        expect(rates.claudesonnet45.variants?.batch).toEqual({
            inputPer1kTokens: 0.00165,
            outputPer1kTokens: 0.00825,
        });
    });

    it('prices Claude Haiku 5.5 at its standard-window rates', async () => {
        const rates = await ratesFromFixture();
        expect(rates.claudehaiku55.rates).toEqual({
            inputPer1kTokens: 0.00011,
            outputPer1kTokens: 0.00055,
            cacheReadPer1kTokens: 0.000011,
            cacheWritePer1kTokens: 0.0001375,
        });
    });

    it('prices Nova 2 Lite from the legacy catalog at its regional rates', async () => {
        const rates = await ratesFromFixture();
        expect(rates.nova2lite.rates).toEqual({
            inputPer1kTokens: 0.00033,
            outputPer1kTokens: 0.00275,
            cacheReadPer1kTokens: 0.0000825,
            cacheWritePer1kTokens: 0,
        });
        expect(rates.nova2lite.variants?.batch).toEqual({
            inputPer1kTokens: 0.000165,
            outputPer1kTokens: 0.001375,
        });
    });

    it('prices Kimi K3 with its only (30-minute) cache write', async () => {
        const rates = await ratesFromFixture();
        expect(rates.kimik3.rates).toEqual({
            inputPer1kTokens: 0.0033,
            outputPer1kTokens: 0.0165,
            cacheReadPer1kTokens: 0.00033,
            cacheWritePer1kTokens: 0.004125,
        });
    });
});

describe('combining the two catalogs', () => {
    it('keeps the legacy rate when both catalogs cover a model', async () => {
        // Gap-fill only: adding Marketplace must not silently reprice the models
        // that already had a rate.
        mockPriceList({
            AmazonBedrock: [
                legacyProduct('USE1-Claude3Sonnet-input-tokens', '0.003'),
                legacyProduct('USE1-Claude3Sonnet-output-tokens', '0.015'),
            ],
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    'Claude 3 Sonnet (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount-Units',
                    '99',
                ),
                marketplaceProduct(
                    'Claude 3 Sonnet (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_OutputTokenCount-Units',
                    '99',
                ),
            ],
        });

        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.claude3sonnet.rates.inputPer1kTokens).toBe(0.003);
    });

    it('fills a model the legacy catalog does not know about', async () => {
        mockPriceList({
            AmazonBedrock: [
                legacyProduct('USE1-Claude3Sonnet-input-tokens', '0.003'),
                legacyProduct('USE1-Claude3Sonnet-output-tokens', '0.015'),
            ],
            AmazonBedrockFoundationModels: [
                marketplaceProduct(
                    'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_InputTokenCount-Units',
                    '3.30',
                ),
                marketplaceProduct(
                    'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                    'USE1-MP:USE1_OutputTokenCount-Units',
                    '16.50',
                ),
            ],
        });

        const rates = await fetchBedrockPriceList('us-east-1');
        expect(Object.keys(rates).sort()).toEqual(['claude3sonnet', 'claudesonnet46']);
    });
});

describe('failure handling', () => {
    it('still returns marketplace rates when the legacy catalog fails', async () => {
        // One catalog failing used to abandon both and return {}.
        const fetchMock = vi.fn(async (_url: string, init: { body: string }) => {
            const { ServiceCode } = JSON.parse(init.body) as { ServiceCode: string };
            if (ServiceCode === 'AmazonBedrock') {
                return {
                    ok: false,
                    status: 500,
                    statusText: 'Internal Error',
                    json: async () => ({}),
                };
            }
            return {
                ok: true,
                status: 200,
                statusText: 'OK',
                json: async () => ({
                    PriceList: [
                        marketplaceProduct(
                            'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                            'USE1-MP:USE1_InputTokenCount-Units',
                            '3.30',
                        ),
                        marketplaceProduct(
                            'Claude Sonnet 4.6 (Amazon Bedrock Edition)',
                            'USE1-MP:USE1_OutputTokenCount-Units',
                            '16.50',
                        ),
                    ],
                }),
            };
        });
        vi.stubGlobal('fetch', fetchMock);

        const rates = await fetchBedrockPriceList('us-east-1');
        expect(rates.claudesonnet46.rates.inputPer1kTokens).toBe(0.0033);
    });

    it('returns an empty map when both catalogs fail, rather than throwing', async () => {
        // Sync must continue on curated pricing alone.
        vi.stubGlobal(
            'fetch',
            vi.fn(async () => {
                throw new Error('network down');
            }),
        );
        await expect(fetchBedrockPriceList('us-east-1')).resolves.toEqual({});
    });
});

describe('one unit vocabulary, shared with the other gateways', () => {
    /**
     * This file used to carry its own copy of the unit parser, the token sides and the
     * field mapping. The copies had already drifted: the local one knew nothing about
     * `computeSeconds`, so a GPU-time price fell into the duration branch, became an
     * unattributed per-second rate, and was then attributed from the model's modalities
     * — pricing a transcription at a GPU rate. These pin the consolidated behaviour.
     */
    it('files GPU time as compute seconds, never as audio or video', async () => {
        mockPriceList({
            AmazonBedrock: [
                legacyProduct('USE1-SomeModel-second', '3.60', 'GPU-Hours'),
            ],
        });

        const rates = await fetchBedrockPriceList('us-east-1');

        // 3.60 per GPU-hour ⇒ 0.001 per compute second, and NOT a media duration.
        expect(rates.somemodel.rates.perComputeSecond).toBeCloseTo(0.001, 8);
        expect(rates.somemodel.perSecondUnattributed).toBeUndefined();
        expect(rates.somemodel.rates.perAudioSecond).toBeUndefined();
    });

    it('normalizes separators in a unit, as the shared parser does', async () => {
        // `1k-tokens` has no word boundary around "1k"; without normalization the rate
        // is read as per-token — a thousandfold overstatement.
        mockPriceList({
            AmazonBedrock: [
                legacyProduct('USE1-SomeModel-input-tokens', '0.003', '1k-tokens'),
                legacyProduct('USE1-SomeModel-output-tokens', '0.015', '1k-tokens'),
            ],
        });

        const rates = await fetchBedrockPriceList('us-east-1');

        expect(rates.somemodel.rates.inputPer1kTokens).toBeCloseTo(0.003, 8);
    });
});

describe('legacySlug', () => {
    it('strips a region prefix', () => {
        expect(legacySlug('USE1-Claude3Sonnet-input-tokens')).toBe('claude3sonnet');
        expect(legacySlug('APN1-Claude3Sonnet-output-tokens')).toBe('claude3sonnet');
    });

    it('keeps a hyphenated model name that has no region prefix', () => {
        // The previous version cut at the first hyphen unconditionally, so this slugged
        // to `sonnet` — a key nothing looks up, which reads as "no rate published" for a
        // model that has one.
        expect(legacySlug('Claude3-Sonnet-input-tokens')).toBe('claude3sonnet');
        expect(legacySlug('Nova-Pro-input-tokens')).toBe('novapro');
    });

    it('returns null for a usagetype that names no dimension', () => {
        expect(legacySlug('USE1-SomeModel-Reserved-Capacity')).toBeNull();
    });
});
