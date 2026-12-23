import {
    DescribeEndpointCommand,
    SageMakerClient,
    type ProductionVariantInstanceType,
} from '@aws-sdk/client-sagemaker';
import { mockClient } from 'aws-sdk-client-mock';
import { beforeEach, describe, expect, it } from 'vitest';

import {
    resetServingInstanceCache,
    resolveServingInstance,
} from '../../infra/serving-instance.js';

const sagemaker = mockClient(SageMakerClient);

const GB = 1e9;
const POOLED = {
    endpointName: 'ml-dev-model-qwen',
    billing: {
        basis: 'instance_hour',
        instanceType: 'ml.p5.4xlarge',
        instanceTypes: 'ml.p5.4xlarge,ml.p4de.24xlarge',
        region: 'us-east-1',
    },
};
const FACTS = JSON.stringify({
    'ml.p5.4xlarge': { gpuCount: 1, vramBytes: 80 * GB, hostMemoryBytes: 0 },
    'ml.p4de.24xlarge': { gpuCount: 8, vramBytes: 80 * GB, hostMemoryBytes: 0 },
});
const withFacts = (facts = FACTS) => ({
    ...POOLED,
    billing: { ...POOLED.billing, instancePoolFacts: facts },
});
// What torch and /proc/meminfo report on a p4de.24xlarge: 8 x A100 80GB.
const P4DE = {
    gpuName: 'NVIDIA A100-SXM4-80GB',
    gpuCount: 8,
    gpuMemoryBytes: 85_000_000_000,
    hostMemoryBytes: 1_100_000_000_000,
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

describe('resolveServingInstance with the hardware the container reported', () => {
    it('picks the matching type with no DescribeEndpoint call, even while scaling', async () => {
        pools(['ml.p5.4xlarge', 0], ['ml.p4de.24xlarge', 0]);
        const serving = await resolveServingInstance(withFacts(), P4DE);
        expect(serving).toEqual({
            instanceType: 'ml.p4de.24xlarge',
            priced: { instanceType: 'ml.p4de.24xlarge', region: 'us-east-1' },
        });
        expect(sagemaker.commandCalls(DescribeEndpointCommand)).toHaveLength(0);
    });

    it('prefers the equal GPU count among types with the same GPU memory', async () => {
        const one = { ...P4DE, gpuCount: 1 };
        expect((await resolveServingInstance(withFacts(), one)).instanceType).toBe('ml.p5.4xlarge');
    });

    it('breaks a tie by the nearest host memory', async () => {
        const facts = JSON.stringify({
            'ml.g6e.xlarge': { gpuCount: 1, vramBytes: 48 * GB, hostMemoryBytes: 32 * GB },
            'ml.g6e.2xlarge': { gpuCount: 1, vramBytes: 48 * GB, hostMemoryBytes: 64 * GB },
            'ml.g6e.4xlarge': { gpuCount: 1, vramBytes: 48 * GB, hostMemoryBytes: 0 },
        });
        const entry = {
            endpointName: 'e',
            billing: {
                basis: 'instance_hour',
                instanceType: 'ml.g6e.xlarge',
                instanceTypes: 'ml.g6e.xlarge,ml.g6e.2xlarge,ml.g6e.4xlarge',
                instancePoolFacts: facts,
            },
        };
        const gpu = { gpuCount: 1, gpuMemoryBytes: 47_700_000_000 };
        expect(
            (await resolveServingInstance(entry, { ...gpu, hostMemoryBytes: 62 * GB })).instanceType,
        ).toBe('ml.g6e.2xlarge');
        expect(
            (await resolveServingInstance(entry, { ...gpu, hostMemoryBytes: 31 * GB })).instanceType,
        ).toBe('ml.g6e.xlarge');
    });

    it('also resolves a gateway location', async () => {
        const serving = await resolveServingInstance(
            { ...withFacts(), gateway: { functionArn: 'x' } },
            P4DE,
        );
        expect(serving.instanceType).toBe('ml.p4de.24xlarge');
    });

    it.each([
        ['GPU memory outside 10 %', { ...P4DE, gpuMemoryBytes: 48_000_000_000 }],
        ['no GPU', { ...P4DE, gpuCount: 0 }],
    ])('falls back to DescribeEndpoint when the hardware matches nothing (%s)', async (_n, hw) => {
        pools(['ml.p5.4xlarge', 1], ['ml.p4de.24xlarge', 0]);
        expect((await resolveServingInstance(withFacts(), hw)).instanceType).toBe('ml.p5.4xlarge');
        expect(sagemaker.commandCalls(DescribeEndpointCommand)).toHaveLength(1);
    });

    it('falls back to the first type when there are no usable facts and DescribeEndpoint fails', async () => {
        sagemaker.on(DescribeEndpointCommand).rejects(new Error('AccessDenied'));
        expect((await resolveServingInstance(POOLED, P4DE)).instanceType).toBe('ml.p5.4xlarge');
        expect((await resolveServingInstance(withFacts('not json'), P4DE)).instanceType).toBe(
            'ml.p5.4xlarge',
        );
    });
});
