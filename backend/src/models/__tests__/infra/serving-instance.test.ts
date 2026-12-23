import {
    DescribeEndpointCommand,
    SageMakerClient,
    type ProductionVariantInstanceType,
} from '@aws-sdk/client-sagemaker';
import { mockClient } from 'aws-sdk-client-mock';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
    SERVING_INSTANCE_CACHE_TTL_MS,
    resetServingInstanceCache,
    resolveServingInstance,
} from '../../infra/serving-instance.js';

const sagemaker = mockClient(SageMakerClient);

const POOLED = {
    endpointName: 'ml-dev-model-qwen',
    billing: {
        basis: 'instance_hour',
        instanceType: 'ml.p5.4xlarge',
        instanceTypes: 'ml.p5.4xlarge,ml.p4de.24xlarge',
        region: 'us-east-1',
    },
};

function pools(...entries: [string, number][]) {
    sagemaker.on(DescribeEndpointCommand).resolves({
        ProductionVariants: [
            {
                VariantName: 'AllTraffic',
                InstancePools: entries.map(([InstanceType, CurrentInstanceCount]) => ({
                    InstanceType: InstanceType as ProductionVariantInstanceType,
                    CurrentInstanceCount,
                })),
            },
        ],
    });
}

beforeEach(() => {
    sagemaker.reset();
    resetServingInstanceCache();
});
afterEach(() => vi.useRealTimers());

describe('resolveServingInstance', () => {
    it('picks the pool that holds an instance, not the first listed', async () => {
        pools(['ml.p5.4xlarge', 0], ['ml.p4de.24xlarge', 1]);
        const serving = await resolveServingInstance(POOLED);
        expect(serving).toEqual({
            instanceType: 'ml.p4de.24xlarge',
            priced: { instanceType: 'ml.p4de.24xlarge', region: 'us-east-1' },
        });
        expect(sagemaker.commandCalls(DescribeEndpointCommand)[0]!.args[0].input).toEqual({
            EndpointName: 'ml-dev-model-qwen',
        });
    });

    it('picks the pool with the most instances when several are active', async () => {
        pools(['ml.p5.4xlarge', 1], ['ml.p4de.24xlarge', 3]);
        expect((await resolveServingInstance(POOLED)).instanceType).toBe('ml.p4de.24xlarge');
    });

    it('falls back to the first listed type when no pool is active', async () => {
        pools(['ml.p5.4xlarge', 0], ['ml.p4de.24xlarge', 0]);
        expect((await resolveServingInstance(POOLED)).instanceType).toBe('ml.p5.4xlarge');
    });

    it('falls back to the first listed type when DescribeEndpoint fails', async () => {
        sagemaker.on(DescribeEndpointCommand).rejects(new Error('AccessDenied'));
        expect((await resolveServingInstance(POOLED)).instanceType).toBe('ml.p5.4xlarge');
    });

    it('makes no call for a single-type Deployment and prices nothing differently', async () => {
        const serving = await resolveServingInstance({
            endpointName: 'e',
            billing: { basis: 'instance_hour', instanceType: 'ml.g5.xlarge' },
        });
        expect(serving).toEqual({ instanceType: 'ml.g5.xlarge' });
        expect(sagemaker.commandCalls(DescribeEndpointCommand)).toHaveLength(0);
    });

    it('keeps the descriptor value with no call for a gateway location', async () => {
        const serving = await resolveServingInstance({ ...POOLED, gateway: { functionArn: 'x' } });
        expect(serving).toEqual({ instanceType: 'ml.p5.4xlarge' });
        expect(sagemaker.commandCalls(DescribeEndpointCommand)).toHaveLength(0);
    });

    it('caches per endpoint for 60 s', async () => {
        vi.useFakeTimers();
        pools(['ml.p4de.24xlarge', 1]);
        await resolveServingInstance(POOLED);
        await resolveServingInstance(POOLED);
        expect(sagemaker.commandCalls(DescribeEndpointCommand)).toHaveLength(1);
        vi.advanceTimersByTime(SERVING_INSTANCE_CACHE_TTL_MS + 1);
        await resolveServingInstance(POOLED);
        expect(sagemaker.commandCalls(DescribeEndpointCommand)).toHaveLength(2);
    });
});
