/**
 * The transfer broker.
 *
 * It copies nothing without the job's recorded routing and residency decision, reads only the
 * job's own staging prefix, writes only to the routed Deployment's location I/O bucket (with
 * the TTL tag and the bucket owner pinned), and fails on a checksum mismatch before any submit.
 */

import { describe, expect, it, vi } from 'vitest';
import {
    transferCost,
    transferInput,
    transferOutput,
    TransferRefusedError,
    type BrokerPorts,
    type TransferRequest,
} from '../../application/transfer-broker.js';
import type { JobRouting } from '../../domain/job-routing.js';
import type { RuntimeModelView } from '../../infra/runtime-descriptors.js';
import { fixtureView } from '../infra/runtime-fixture.js';

const DID = '01JC8ZK00000000000000000LC';
const REQ: TransferRequest = {
    tenantId: 't-1',
    jobId: 'job-1',
    installationId: 'iid-1',
    deploymentId: DID,
    routingDecisionId: 'rd-1',
    sourceUri: 's3://home-pipeline/modelctl-transfer/t-1/job-1/source',
};

const routing = (over: Partial<JobRouting> = {}): JobRouting => ({
    deploymentId: DID,
    locationId: 'loc-a',
    driverId: 'sagemaker-async',
    driverVersion: '1.0.0',
    routingDecisionId: 'rd-1',
    installationId: 'iid-1',
    attempt: 0,
    acceptance: 'pending',
    decidedAt: '2026-11-16T00:00:00Z',
    residency: { decision: 'allowed', inputLocationId: 'home', targetLocationId: 'loc-a' },
    ...over,
});

function view(): RuntimeModelView {
    const base = fixtureView();
    const d = base.deployments[0]!;
    return {
        ...base,
        deployments: [
            {
                ...d,
                deploymentId: DID,
                locationId: 'loc-a',
                targetDescriptor: {
                    ...d.targetDescriptor!,
                    locationId: 'loc-a',
                    gateway: { functionArn: 'arn:aws:lambda:eu-central-1:111122223333:function:gw' },
                    io: {
                        bucket: 'ml-dev-modelctl-io-111122223333-eu-central-1',
                        inputPrefix: 'models-io/m/async-input',
                        outputPrefix: 'models-io/m/async-output',
                        failurePrefix: 'models-io/m/async-failure',
                    },
                    billing: { basis: 'instance_hour', accountId: '111122223333', region: 'eu-central-1', transferPerGbUsd: '0.020000' },
                },
            },
        ],
    } as RuntimeModelView;
}

function ports(over: Partial<BrokerPorts> = {}): BrokerPorts & { copy: ReturnType<typeof vi.fn> } {
    return {
        homeBucket: 'home-pipeline',
        readRouting: async () => routing(),
        readView: async () => view(),
        head: async () => ({ bytes: 42, sha256: 'c2hhMjU2' }),
        copy: vi.fn(async () => ({ sha256: 'c2hhMjU2' })),
        now: () => new Date('2026-11-16T12:00:00Z'),
        ...over,
    } as BrokerPorts & { copy: ReturnType<typeof vi.fn> };
}

async function refusal(p: BrokerPorts, req: TransferRequest = REQ): Promise<string> {
    try {
        await transferInput(req, p);
    } catch (error) {
        if (error instanceof TransferRefusedError) return error.code;
        throw error;
    }
    return 'none';
}

describe('transferInput', () => {
    it('copies into the location with the TTL tag, the owner pinned and the checksum checked', async () => {
        const p = ports();
        const record = await transferInput(REQ, p);
        expect(p.copy).toHaveBeenCalledWith({
            sourceBucket: 'home-pipeline',
            sourceKey: 'modelctl-transfer/t-1/job-1/source',
            bucket: 'ml-dev-modelctl-io-111122223333-eu-central-1',
            key: `models-io/${DID}/job-1/input/source`,
            tagging: 'medialake:ttl=7d',
            expectedBucketOwner: '111122223333',
            // The target bucket's region: S3 answers PermanentRedirect from another endpoint.
            region: 'eu-central-1',
        });
        expect(record).toMatchObject({
            targetUri: `s3://ml-dev-modelctl-io-111122223333-eu-central-1/models-io/${DID}/job-1/input/source`,
            sourceLocationId: 'home',
            targetLocationId: 'loc-a',
            bytes: 42,
            estimatedCostUsd: 0, // 42 bytes round to $0
        });
    });

    it.each([
        ['no routing', { readRouting: async () => null }],
        ['another decision', { readRouting: async () => routing({ routingDecisionId: 'rd-2' }) }],
        ['no residency decision', { readRouting: async () => routing({ residency: undefined }) }],
        [
            'a decision for another location',
            {
                readRouting: async () =>
                    routing({ residency: { decision: 'allowed', inputLocationId: 'home', targetLocationId: 'loc-b' } }),
            },
        ],
    ])('copies nothing with %s', async (_label, over) => {
        const p = ports(over as Partial<BrokerPorts>);
        expect(await refusal(p)).toBe('TRANSFER_NOT_DECIDED');
        expect(p.copy).not.toHaveBeenCalled();
    });

    it.each([
        's3://other-bucket/modelctl-transfer/t-1/job-1/source',
        's3://home-pipeline/modelctl-transfer/t-2/job-1/source',
        's3://home-pipeline/modelctl-transfer/t-1/job-1/../../secret',
        's3://home-pipeline/media/asset.jpg',
    ])('reads nothing outside the job staging prefix: %s', async (sourceUri) => {
        const p = ports();
        expect(await refusal(p, { ...REQ, sourceUri })).toBe('TRANSFER_SOURCE_REFUSED');
        expect(p.copy).not.toHaveBeenCalled();
    });

    it('fails on a checksum mismatch, and on a source without one', async () => {
        expect(await refusal(ports({ copy: vi.fn(async () => ({ sha256: 'b3RoZXI=' })) }))).toBe(
            'TRANSFER_CHECKSUM_MISMATCH',
        );
        const p = ports({ head: async () => ({ bytes: 1, sha256: undefined }) });
        expect(await refusal(p)).toBe('TRANSFER_CHECKSUM_MISMATCH');
        expect(p.copy).not.toHaveBeenCalled();
    });

    it('refuses a home Deployment or one without an I/O bucket', async () => {
        const home = view();
        home.deployments[0] = { ...home.deployments[0]!, locationId: 'home' };
        expect(await refusal(ports({ readView: async () => home }))).toBe('TRANSFER_TARGET_UNKNOWN');
        expect(await refusal(ports({ readView: async () => null }))).toBe('TRANSFER_TARGET_UNKNOWN');
    });
});

describe('transferCost', () => {
    it('prices decimal GB at the rate and is null without one', () => {
        expect(transferCost(1_709_258, '0.020000')).toBe(0.000034);
        expect(transferCost(5e9, '0.02')).toBe(0.1);
        expect(transferCost(5e9, undefined)).toBeNull();
        expect(transferCost(5e9, 'n/a')).toBeNull();
    });
});

describe('transferOutput (outputs over the gateway fetch)', () => {
    const OUT = 's3://ml-dev-modelctl-io-111122223333-eu-central-1/models-io/m/async-output/results/job-1/images/0.png';
    const req = (sourceUri = OUT): TransferRequest => ({ ...REQ, sourceUri, direction: 'output' });

    it("copies the job's own result into home's transfer prefix and prices it", async () => {
        const p = ports({ homeAccount: '999988887777', homeRegion: 'eu-west-1', head: async () => ({ bytes: 9e6, sha256: 'b3V0' }) });
        const record = await transferOutput(req(), p);
        expect(p.copy).toHaveBeenCalledWith({
            sourceBucket: 'ml-dev-modelctl-io-111122223333-eu-central-1',
            sourceKey: 'models-io/m/async-output/results/job-1/images/0.png',
            bucket: 'home-pipeline',
            key: 'modelctl-transfer/t-1/job-1/output/images/0.png',
            tagging: 'medialake:ttl=7d',
            expectedBucketOwner: '999988887777',
            expectedSourceBucketOwner: '111122223333',
            region: 'eu-west-1',
        });
        expect(record).toMatchObject({
            direction: 'output',
            targetUri: 's3://home-pipeline/modelctl-transfer/t-1/job-1/output/images/0.png',
            sourceLocationId: 'loc-a',
            targetLocationId: 'home',
            bytes: 9e6,
            estimatedCostUsd: 0.00018,
        });
    });

    it.each([
        ['another job', OUT.replace('/job-1/', '/job-2/')],
        ['another bucket', OUT.replace('ml-dev-modelctl-io-111122223333', 'someone-else')],
        ['outside the results', 's3://ml-dev-modelctl-io-111122223333-eu-central-1/models-io/m/async-input/x.json'],
        ['a parent path', OUT.replace('images/0.png', '../job-2/images/0.png')],
    ])('refuses %s', async (_name, uri) => {
        const p = ports();
        await expect(transferOutput(req(uri), p)).rejects.toMatchObject({ code: 'TRANSFER_SOURCE_REFUSED' });
        expect(p.copy).not.toHaveBeenCalled();
    });

    it('copies nothing without the recorded decision', async () => {
        const p = ports({ readRouting: async () => null });
        await expect(transferOutput(req(), p)).rejects.toMatchObject({ code: 'TRANSFER_NOT_DECIDED' });
        expect(p.copy).not.toHaveBeenCalled();
    });
});
