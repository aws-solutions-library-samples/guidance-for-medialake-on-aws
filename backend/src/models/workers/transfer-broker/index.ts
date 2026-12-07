/**
 * `models-transfer-broker`: copies one job input from home into a location.
 *
 * Invoked synchronously by the async job worker, never by a user or an event. Its role is the
 * only home principal a location's `modelctl-io` bucket and key accept for job inputs (foundation
 * 1.5.0), and it reads only home's `modelctl-transfer/` staging prefix. The checks themselves are
 * in `application/transfer-broker.ts`.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { CopyObjectCommand, HeadObjectCommand, S3Client } from '@aws-sdk/client-s3';
import {
    transferInput,
    transferOutput,
    TransferRefusedError,
    type BrokerPorts,
    type TransferRequest,
} from '../../application/transfer-broker.js';
import { getJobRouting } from '../../infra/invocation-repository.js';
import { runtimeDescriptors } from '../../infra/runtime-descriptors.js';

const logger = new Logger({ serviceName: 'models-transfer-broker' });
const s3 = new S3Client({});
/** One client per target region: a copy is sent to the target bucket's regional endpoint. */
const regional = new Map<string, S3Client>();
function s3For(region: string | undefined): S3Client {
    if (!region) return s3;
    let client = regional.get(region);
    if (!client) {
        client = new S3Client({ region });
        regional.set(region, client);
    }
    return client;
}

function ports(): BrokerPorts {
    const descriptors = runtimeDescriptors();
    return {
        homeBucket: process.env.PIPELINE_BUCKET ?? '',
        homeAccount: process.env.HOME_ACCOUNT_ID,
        homeRegion: process.env.AWS_REGION,
        readRouting: getJobRouting,
        readView: async (installationId) => (descriptors ? descriptors.byInstallationId(installationId) : null),
        async head(bucket, key) {
            const out = await s3For(process.env.AWS_REGION).send(new HeadObjectCommand({ Bucket: bucket, Key: key, ChecksumMode: 'ENABLED' }));
            return { bytes: Number(out.ContentLength ?? 0), sha256: out.ChecksumSHA256 };
        },
        async copy(input) {
            const out = await s3For(input.region).send(
                new CopyObjectCommand({
                    Bucket: input.bucket,
                    Key: input.key,
                    CopySource: `${input.sourceBucket}/${input.sourceKey.split('/').map(encodeURIComponent).join('/')}`,
                    ChecksumAlgorithm: 'SHA256',
                    TaggingDirective: 'REPLACE',
                    Tagging: input.tagging,
                    MetadataDirective: 'COPY',
                    ExpectedBucketOwner: input.expectedBucketOwner || undefined,
                    ExpectedSourceBucketOwner: input.expectedSourceBucketOwner,
                }),
            );
            return { sha256: out.CopyObjectResult?.ChecksumSHA256 };
        },
        now: () => new Date(),
    };
}

export type BrokerResponse =
    | { ok: true; transfer: Awaited<ReturnType<typeof transferInput>> }
    | { ok: false; code: string; message: string };

export async function handler(event: TransferRequest): Promise<BrokerResponse> {
    try {
        const transfer =
            event.direction === 'output' ? await transferOutput(event, ports()) : await transferInput(event, ports());
        logger.info('input transferred', {
            jobId: event.jobId,
            deploymentId: event.deploymentId,
            targetLocationId: transfer.targetLocationId,
            bytes: transfer.bytes,
        });
        return { ok: true, transfer };
    } catch (error) {
        if (error instanceof TransferRefusedError) {
            logger.warn('transfer refused', { jobId: event.jobId, code: error.code, reason: error.message });
            return { ok: false, code: error.code, message: error.message };
        }
        throw error;
    }
}
