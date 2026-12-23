/**
 * Pricing the models this deployment runs itself, and Amazon Transcribe, from the
 * AWS Price List — the gap that left every such job PRICING_UNAVAILABLE.
 */

import { DescribeEndpointCommand, SageMakerClient } from '@aws-sdk/client-sagemaker';
import { mockClient } from 'aws-sdk-client-mock';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@aws-sdk/credential-provider-node', () => ({
    defaultProvider: () => async () => ({ accessKeyId: 'AKIDEXAMPLE', secretAccessKey: 'secret' }),
}));

import {
    _resetFetchFn,
    _setFetchFn,
    bareUsagetype,
    billingFromTarget,
    fetchInternalModelRates,
    fetchTranscribeRates,
    pickPrice,
} from '../../infra/compute-pricing.js';
import { parseBilledReport } from '../../infra/internal-lambda.js';
import { resetServingInstanceCache } from '../../infra/serving-instance.js';
import { fixtureView, singleTypeFixtureView } from './runtime-fixture.js';

/** A Price List product in the shape GetProducts returns (each a JSON string). */
function product(usagetype: string, usd: string, unit: string, extra: Record<string, unknown> = {}) {
    return JSON.stringify({
        product: { attributes: { usagetype } },
        terms: {
            OnDemand: {
                T: {
                    effectiveDate: '2026-10-01T00:00:00Z',
                    priceDimensions: { D: { unit, beginRange: '0', pricePerUnit: { USD: usd } }, ...extra },
                },
            },
        },
    });
}

/** Answer GetProducts by service code + filters, recording each request body. */
function stubPriceList(byService: Record<string, (filters: Record<string, string>) => string[]>) {
    const bodies: Array<Record<string, unknown>> = [];
    _setFetchFn((async (_url: string, init: { body: string }) => {
        const body = JSON.parse(init.body) as { ServiceCode: string; Filters: { Field: string; Value: string }[] };
        bodies.push(body);
        const filters = Object.fromEntries(body.Filters.map((f) => [f.Field, f.Value]));
        return new Response(JSON.stringify({ PriceList: byService[body.ServiceCode]?.(filters) ?? [] }));
    }) as never);
    return bodies;
}

afterEach(() => _resetFetchFn());

describe('pickPrice', () => {
    it('strips the region prefix and takes the first tier', () => {
        expect(bareUsagetype('USE1-Lambda-GB-Second-ARM')).toBe('Lambda-GB-Second-ARM');
        const tiered = JSON.parse(product('USE1-Lambda-GB-Second-ARM', '0.0000133334', 'Lambda-GB-Second'));
        tiered.terms.OnDemand.T.priceDimensions.E = {
            unit: 'Lambda-GB-Second',
            beginRange: '7500000000',
            pricePerUnit: { USD: '0.0000120001' },
        };
        expect(pickPrice([tiered], (b) => b === 'Lambda-GB-Second-ARM')?.usd).toBe(0.0000133334);
    });

    it('returns null rather than a guess when nothing matches', () => {
        expect(pickPrice([JSON.parse(product('USE1-Other', '1', 'Hrs'))], (b) => b === 'Host:ml.g5.xlarge')).toBeNull();
    });
});

describe('fetchInternalModelRates', () => {
    it('prices a SageMaker model per GPU second and a Lambda model per GB-second', async () => {
        const bodies = stubPriceList({
            AmazonSageMaker: (f) =>
                f.instanceName === 'ml.g5.xlarge'
                    ? [product('USE1-Notebk:ml.g5.xlarge', '1.41', 'Hrs'), product('USE1-Host:ml.g5.xlarge', '1.408', 'Hrs')]
                    : [],
            AWSLambda: (f) =>
                f.group === 'AWS-Lambda-Duration-ARM'
                    ? [product('USE1-Lambda-GB-Second-ARM', '0.0000133334', 'Lambda-GB-Second')]
                    : f.group === 'AWS-Lambda-Requests-ARM'
                      ? [product('USE1-Request-ARM', '0.0000002', 'Requests')]
                      : [],
        });

        const rates = await fetchInternalModelRates('us-east-1', [
            { modelId: 'moss', billing: { runtime: 'sagemaker-async', instanceType: 'ml.g5.xlarge' } },
            { modelId: 'whisper', billing: { runtime: 'lambda', memoryMb: 6144, architecture: 'arm64' } },
            { modelId: 'unbilled' },
        ]);

        // Hosting, not the notebook row that shares the instance name.
        expect(rates.moss.rates.perComputeSecond).toBeCloseTo(1.408 / 3600, 12);
        expect(rates.whisper.rates.perComputeSecond).toBeCloseTo(6 * 0.0000133334, 12);
        expect(rates.whisper.rates.per1kRequests).toBeCloseTo(0.0002, 12);
        expect(rates.moss.source).toBe('aws-price-list');
        expect(rates.unbilled).toBeUndefined();
        expect(bodies.every((b) => (b.Filters as { Field: string }[]).some((x) => x.Field === 'regionCode'))).toBe(true);
    });

    it('leaves a model unpriced when the Price List has no rate for it', async () => {
        stubPriceList({ AmazonSageMaker: () => [] });
        const rates = await fetchInternalModelRates('us-east-1', [
            { modelId: 'moss', billing: { runtime: 'sagemaker-async', instanceType: 'ml.g5.xlarge' } },
        ]);
        expect(rates).toEqual({});
    });

    it('leaves a model unpriced when the Price List call fails', async () => {
        _setFetchFn((async () => new Response('nope', { status: 500 })) as never);
        const rates = await fetchInternalModelRates('us-east-1', [
            { modelId: 'moss', billing: { runtime: 'sagemaker-async', instanceType: 'ml.g5.xlarge' } },
        ]);
        expect(rates).toEqual({});
    });
});

describe('pricing from the Deployment', () => {
    it('takes instanceType AND region from the Deployment target descriptor', () => {
        const target = singleTypeFixtureView().deployments[0]!.targetDescriptor!;
        expect(billingFromTarget(target)).toEqual({
            runtime: 'sagemaker-async',
            instanceType: 'ml.g5.xlarge',
            region: 'eu-west-1',
        });
        expect(billingFromTarget({ ...target, driverId: 'lambda-container' })).toBeUndefined();
        expect(billingFromTarget({ ...target, billing: { basis: 'instance_hour' } })).toBeUndefined();
    });

    it("prices at the Deployment's region, not the caller's", async () => {
        const bodies = stubPriceList({
            AmazonSageMaker: (f) =>
                f.regionCode === 'eu-west-1' && f.instanceName === 'ml.g5.xlarge'
                    ? [product('EU-Host:ml.g5.xlarge', '1.58', 'Hrs')]
                    : [product('USE1-Host:ml.g5.xlarge', '1.408', 'Hrs')],
        });
        const target = singleTypeFixtureView().deployments[0]!.targetDescriptor!;
        const rates = await fetchInternalModelRates('us-east-1', [
            { modelId: 'moss', billing: billingFromTarget(target) },
            { modelId: 'other', billing: { runtime: 'sagemaker-async', instanceType: 'ml.g5.xlarge' } },
        ]);
        expect(rates.moss.rates.perComputeSecond).toBeCloseTo(1.58 / 3600, 12);
        // No region on the billing facts: the caller's region applies.
        expect(rates.other.rates.perComputeSecond).toBeCloseTo(1.408 / 3600, 12);
        // One Price List read per (region, instance type).
        expect(bodies).toHaveLength(2);
    });
});

describe('fetchTranscribeRates', () => {
    it('prices the batch row per audio second', async () => {
        stubPriceList({
            transcribe: () => [
                product('USE1-StreamingAudio', '0.0001666', 'second'),
                product('USE1-TranscribeAudio', '0.0001', 'second'),
            ],
        });
        const rates = await fetchTranscribeRates('us-east-1');
        expect(rates.batch.rates).toEqual({ perAudioSecond: 0.0001 });
    });
});

describe('parseBilledReport', () => {
    const tail = (s: string) => Buffer.from(s).toString('base64');

    it('reads billed duration and memory from the REPORT line', () => {
        const log =
            'START RequestId: x\nsome output\nEND RequestId: x\n' +
            'REPORT RequestId: x\tDuration: 2318.44 ms\tBilled Duration: 2319 ms\tMemory Size: 6144 MB\tMax Memory Used: 2900 MB\n';
        expect(parseBilledReport(tail(log))).toEqual({ billedSeconds: 2.319, memoryMb: 6144 });
    });

    it('reports nothing measured when there is no REPORT line', () => {
        expect(parseBilledReport(tail('truncated output only'))).toEqual({});
        expect(parseBilledReport(undefined)).toEqual({});
    });
});

describe('pricing a pooled SageMaker model', () => {
    const sagemaker = mockClient(SageMakerClient);
    beforeEach(() => {
        sagemaker.reset();
        resetServingInstanceCache();
    });

    const pooled = {
        runtime: 'sagemaker-async' as const,
        instanceType: 'ml.p5.4xlarge',
        instanceTypes: ['ml.p5.4xlarge', 'ml.p4de.24xlarge'],
        endpointName: 'ep',
        region: 'us-east-1',
    };
    const stub = () =>
        stubPriceList({
            AmazonSageMaker: (f) => [
                product(
                    `USE1-Host:${f.instanceName}`,
                    f.instanceName === 'ml.p5.4xlarge' ? '7.2' : '36',
                    'Hrs',
                ),
            ],
        });

    it('lists every pool type and leaves the base to the cheapest when scaled to zero', async () => {
        stub();
        sagemaker.on(DescribeEndpointCommand).resolves({
            ProductionVariants: [
                {
                    VariantName: 'AllTraffic',
                    InstancePools: [{ InstanceType: 'ml.p5.4xlarge', CurrentInstanceCount: 0 }],
                },
            ],
        });
        const rates = await fetchInternalModelRates('us-east-1', [{ modelId: 'm', billing: pooled }]);
        expect(rates.m.rates).toEqual({});
        expect(rates.m.tiers?.['ml.p5.4xlarge']?.perComputeSecond).toBeCloseTo(7.2 / 3600, 12);
        expect(rates.m.tiers?.['ml.p4de.24xlarge']?.perComputeSecond).toBeCloseTo(36 / 3600, 12);
    });

    it('uses the type that is serving when the endpoint is running', async () => {
        stub();
        sagemaker.on(DescribeEndpointCommand).resolves({
            ProductionVariants: [
                {
                    VariantName: 'AllTraffic',
                    InstancePools: [{ InstanceType: 'ml.p4de.24xlarge', CurrentInstanceCount: 1 }],
                },
            ],
        });
        const rates = await fetchInternalModelRates('us-east-1', [{ modelId: 'm', billing: pooled }]);
        expect(rates.m.rates.perComputeSecond).toBeCloseTo(36 / 3600, 12);
        expect(Object.keys(rates.m.tiers ?? {})).toHaveLength(2);
    });

    it('shows the pool when the endpoint cannot be described', async () => {
        stub();
        sagemaker.on(DescribeEndpointCommand).rejects(new Error('ValidationException'));
        const rates = await fetchInternalModelRates('us-east-1', [{ modelId: 'm', billing: pooled }]);
        expect(rates.m.rates).toEqual({});
        expect(Object.keys(rates.m.tiers ?? {})).toHaveLength(2);
    });

    it('carries the pool and endpoint from the target descriptor', () => {
        const target = fixtureView().deployments[0]!.targetDescriptor!;
        const billing = billingFromTarget({
            ...target,
            endpointName: 'ep',
            billing: { ...target.billing, instanceTypes: 'ml.g5.xlarge,ml.g6e.xlarge' },
        });
        expect(billing).toMatchObject({ instanceTypes: ['ml.g5.xlarge', 'ml.g6e.xlarge'], endpointName: 'ep' });
    });
});
