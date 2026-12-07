/**
 * Tests for the AgentCore infrastructure rate gateway.
 *
 * The usagetypes, units and prices below are the REAL ones, read from the live AWS
 * Price List offer `AmazonBedrockAgentCore` (version 20260814004050, us-east-1). They
 * are what retired the seed file this replaces — and the retired file's eight values
 * are reproduced exactly by this parser, which is what confirms the per-1k conversion
 * rather than assuming it.
 */

import { describe, it, expect, afterEach, vi } from 'vitest';

// The gateway signs with SigV4; the test environment has no credentials and does not
// need real ones, since the HTTP call itself is stubbed.
vi.mock('@aws-sdk/credential-provider-node', () => ({
    defaultProvider: () => async () => ({ accessKeyId: 'AKIA', secretAccessKey: 'secret' }),
}));
import {
    fetchAgentCoreRates,
    scaleDecimal,
    _setFetchFn,
    _resetFetchFn,
} from '../../infra/agentcore-pricing.js';

/** A Price List product in the shape GetProducts returns (JSON strings). */
function product(usagetype: string, unit: string, usd: string, effectiveDate = '2026-08-01T00:00:00Z') {
    return JSON.stringify({
        product: { attributes: { usagetype } },
        terms: {
            OnDemand: {
                sku1: {
                    effectiveDate,
                    priceDimensions: { d1: { unit, pricePerUnit: { USD: usd } } },
                },
            },
        },
    });
}

function stubPriceList(products: string[]) {
    return vi.fn(async () => ({
        ok: true,
        status: 200,
        statusText: 'OK',
        json: async () => ({ PriceList: products }),
    }) as unknown as Response);
}

afterEach(() => {
    _resetFetchFn();
    vi.restoreAllMocks();
});

describe('fetchAgentCoreRates — the verified usagetypes', () => {
    it('assembles the runtime dimension from its two components', async () => {
        _setFetchFn(
            stubPriceList([
                product('USE1-Runtime:Consumption-based:vCPU', 'vCPU-Hours', '0.0895000000'),
                product('USE1-Runtime:Consumption-based:Memory', 'GB-Hours', '0.0094500000'),
            ]),
        );

        const rows = await fetchAgentCoreRates('us-east-1');

        expect(rows).toHaveLength(1);
        expect(rows[0]).toMatchObject({
            dimension: 'agentcore_runtime',
            region: 'us-east-1',
            values: { per_vcpu_hour: '0.0895', per_gb_hour: '0.00945' },
            currency: 'USD',
        });
    });

    it.each([
        [
            'Memory:Consumption-based:Short-Term-Memory',
            'Events',
            '0.0002500000',
            'agentcore_memory_events',
            '0.25',
        ],
        [
            'Memory:Consumption-based:Long-Term-Memory-Retrieval',
            'Memory-Retrieved',
            '0.0005000000',
            'agentcore_memory_retrievals',
            '0.5',
        ],
        [
            'Memory:Consumption-based:Long-Term-Memory-Storage:Built-in-memory',
            'MemoryStored-Month',
            '0.0007500000',
            'agentcore_memory_storage',
            '0.75',
        ],
        [
            'Memory:Consumption-based:Long-Term-Memory-Storage:Custom-memory',
            'MemoryStored-Month',
            '0.0002500000',
            'agentcore_memory_storage_custom',
            '0.25',
        ],
        [
            'Gateway:Consumption-based:API-Invocations',
            'Invocations',
            '0.0000050000',
            'gateway_invocations',
            '0.005',
        ],
        [
            'Gateway:Consumption-based:Search-API',
            'Invocations',
            '0.0000250000',
            'gateway_search',
            '0.025',
        ],
        [
            'Gateway:Consumption-based:Tool-Indexing',
            'ToolIndex-Month',
            '0.0002000000',
            'gateway_tool_indexing',
            '0.2',
        ],
    ])('maps %s to %s per_1k', async (usagetype, unit, usd, dimension, expected) => {
        // Each expected value is what the retired seed file held, reproduced from the
        // published per-unit price. The agreement is the evidence that the x1000
        // conversion is right.
        _setFetchFn(stubPriceList([product(usagetype, unit, usd)]));

        const rows = await fetchAgentCoreRates('us-east-1');

        expect(rows[0].dimension).toBe(dimension);
        expect(rows[0].values.per_1k).toBe(expected);
    });

    it('ignores the thousands of instance-based runtime rows', async () => {
        // The offer carries ~6,400 EC2-shaped `Runtime:Instance-based:{type}:Management-Hours`
        // products. They are not consumption rates and must not become one.
        _setFetchFn(
            stubPriceList([
                product('USE1-Runtime:Instance-based:c5d.9xlarge:Management-Hours', 'Hrs', '1.234'),
                product('USE1-Runtime:Consumption-based:vCPU', 'vCPU-Hours', '0.0895000000'),
            ]),
        );

        const rows = await fetchAgentCoreRates('us-east-1');

        expect(rows).toHaveLength(1);
        expect(rows[0].values).toEqual({ per_vcpu_hour: '0.0895' });
    });

    it('leaves unmeasured AgentCore dimensions unmapped', async () => {
        // The offer also prices BrowserTool, CodeInterpreter, Evaluations,
        // Knowledge-Base, Policy and WebSearchTool. Recording a rate for consumption
        // nothing measures would be a number with no fact to attach to.
        _setFetchFn(
            stubPriceList([
                product('USE1-WebSearchTool:Consumption-based:Queries', 'Queries', '0.0070000000'),
                product('USE1-BrowserTool:Consumption-based:vCPU', 'vCPU-Hours', '0.0895000000'),
            ]),
        );

        expect(await fetchAgentCoreRates('us-east-1')).toEqual([]);
    });

    it('carries the published effective date as the rate version', async () => {
        // The version has to change exactly when AWS changes the price, because a
        // consumer pins it onto every cost fact it produces.
        _setFetchFn(
            stubPriceList([
                product(
                    'USE1-Gateway:Consumption-based:Search-API',
                    'Invocations',
                    '0.0000250000',
                    '2026-08-14T00:40:50Z',
                ),
            ]),
        );

        const rows = await fetchAgentCoreRates('us-east-1');

        expect(rows[0].rateVersion).toBe('2026-08-14T00:40:50Z');
        expect(rows[0].effectiveFrom).toBe('2026-08-14T00:40:50Z');
    });

    it('propagates a Price List failure rather than persisting nothing quietly', async () => {
        // The caller logs and keeps the previously persisted rates; swallowing it here
        // would make an outage indistinguishable from "AWS publishes no rates".
        _setFetchFn(
            vi.fn(async () => ({ ok: false, status: 503, statusText: 'Slow Down' }) as Response),
        );

        await expect(fetchAgentCoreRates('us-east-1')).rejects.toThrow(/503/);
    });
});

describe('scaleDecimal', () => {
    it('scales without going through a float', () => {
        // `Number('0.00025') * 1000` is 0.25000000000000006. These are money.
        expect(scaleDecimal('0.0002500000', 1000)).toBe('0.25');
        expect(scaleDecimal('0.0000050000', 1000)).toBe('0.005');
        expect(scaleDecimal('0.0002000000', 1000)).toBe('0.2');
        expect(scaleDecimal('0.0895000000', 1)).toBe('0.0895');
    });

    it('handles a value whose scaled form has no fraction', () => {
        expect(scaleDecimal('0.001', 1000)).toBe('1');
        expect(scaleDecimal('2', 1000)).toBe('2000');
    });

    it('refuses a value that is not a plain decimal', () => {
        expect(scaleDecimal('N/A', 1000)).toBeNull();
        expect(scaleDecimal('', 1000)).toBeNull();
        expect(scaleDecimal('1e-7', 1000)).toBeNull();
    });
});
