/**
 * The transfer broker: one job input from home into a location.
 *
 * A Deployment outside home reads its inputs from its own location's `modelctl-io` bucket,
 * never from home buckets. The worker stages the input under home's transfer prefix; the
 * broker then copies it to `models-io/<deploymentId>/<jobId>/input/` in that location, but only
 * after it has read, from the job item, that the job is pinned to that Deployment and that the
 * pin recorded an `allowed` residency decision. Without that record it copies nothing.
 *
 * The copy carries `medialake:ttl=7d` (the location's tag-filtered lifecycle rule expires it,
 * and its bucket policy refuses an untagged write), a SHA-256 checksum that must equal the
 * source's, and `ExpectedBucketOwner`, so a bucket name that resolves to another account is
 * refused. The result is the transfer record the worker writes on the job.
 *
 * The other direction, `transferOutput`, copies one job output larger than the location
 * gateway's 4.5 MB `fetch` back to home: only an object under the pinned Deployment's own
 * `<outputPrefix>/results/<jobId>/`, into `modelctl-transfer/<tenant>/<job>/output/<name>`.
 * The worker then reads it from home and checks it against the SHA-256 and size the result
 * recorded, so a copy that differs is refused there.
 *
 * Pure: S3, the job read and the descriptors are injected.
 */

import { HOME_LOCATION_ID, type RuntimeModelView } from '../infra/runtime-descriptors.js';
import type { JobRouting } from '../domain/job-routing.js';

export const TRANSFER_TTL_TAG = 'medialake:ttl=7d';
/** Under the home pipeline bucket; the broker reads nothing else in home. */
export const TRANSFER_STAGING_ROOT = 'modelctl-transfer';

export type TransferRefusal =
    | 'TRANSFER_NOT_DECIDED'
    | 'TRANSFER_SOURCE_REFUSED'
    | 'TRANSFER_TARGET_UNKNOWN'
    | 'TRANSFER_CHECKSUM_MISMATCH';

export class TransferRefusedError extends Error {
    constructor(
        readonly code: TransferRefusal,
        message: string,
    ) {
        super(message);
        this.name = 'TransferRefusedError';
    }
}

export interface TransferRequest {
    tenantId: string;
    jobId: string;
    installationId: string;
    deploymentId: string;
    routingDecisionId: string;
    /**
     * Input: `s3://<home pipeline bucket>/modelctl-transfer/<tenantId>/<jobId>/<name>`.
     * Output: `s3://<location io bucket>/<outputPrefix>/results/<jobId>/<path>`.
     */
    sourceUri: string;
    /** Default `input`. */
    direction?: 'input' | 'output';
}

/** What the worker records on the job: bytes, source and target, cost. */
export interface TransferRecord {
    direction: 'input' | 'output';
    sourceUri: string;
    targetUri: string;
    sourceLocationId: string;
    targetLocationId: string;
    bytes: number;
    sha256: string;
    /**
     * `bytes` at the Deployment's `billing.transferPerGbUsd` (home to its region, from the
     * Price List when the Deployment became ready); `null` when unpriced.
     */
    estimatedCostUsd: number | null;
    copiedAt: string;
}

export interface BrokerPorts {
    homeBucket: string;
    /** Home's account and region: the owner and endpoint of a copy into home. */
    homeAccount?: string;
    homeRegion?: string;
    readRouting(tenantId: string, jobId: string): Promise<JobRouting | null>;
    readView(installationId: string): Promise<RuntimeModelView | null>;
    /** `HeadObject` with the SHA-256 checksum. */
    head(bucket: string, key: string): Promise<{ bytes: number; sha256: string | undefined }>;
    /** Server-side `CopyObject`; returns the new object's SHA-256 checksum. */
    copy(input: {
        sourceBucket: string;
        sourceKey: string;
        bucket: string;
        key: string;
        tagging: string;
        expectedBucketOwner: string;
        /** The source bucket's owner, checked on a copy out of a location. */
        expectedSourceBucketOwner?: string;
        /** The target bucket's region: S3 refuses a request sent to another region's endpoint. */
        region: string | undefined;
    }): Promise<{ sha256: string | undefined }>;
    now(): Date;
}

function parseS3(uri: string): { bucket: string; key: string } | null {
    const m = /^s3:\/\/([^/]+)\/(.+)$/.exec(uri);
    return m ? { bucket: m[1]!, key: m[2]! } : null;
}

const SAFE_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;

/** The recorded routing decision, or a refusal: nothing is copied without it. */
async function decidedRouting(req: TransferRequest, ports: BrokerPorts): Promise<JobRouting> {
    const routing = await ports.readRouting(req.tenantId, req.jobId);
    if (
        !routing ||
        routing.routingDecisionId !== req.routingDecisionId ||
        routing.deploymentId !== req.deploymentId ||
        routing.residency?.decision !== 'allowed' ||
        routing.residency.targetLocationId !== routing.locationId
    ) {
        throw new TransferRefusedError(
            'TRANSFER_NOT_DECIDED',
            `job ${req.jobId} has no recorded routing and residency decision for ${req.deploymentId}`,
        );
    }
    return routing;
}

/** Above this an output does not fit the gateway's `fetch` and is copied home instead. */
export const GATEWAY_FETCH_MAX_BYTES = 4_500_000;
const SAFE_PATH = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}(\/[A-Za-z0-9][A-Za-z0-9._-]{0,127}){0,3}$/;

export async function transferOutput(req: TransferRequest, ports: BrokerPorts): Promise<TransferRecord> {
    await decidedRouting(req, ports);
    const view = await ports.readView(req.installationId);
    const d = view?.deployments.find((x) => x.deploymentId === req.deploymentId);
    const target = d?.targetDescriptor;
    const owner = target?.billing.accountId;
    if (!d || !target?.io || d.locationId === HOME_LOCATION_ID || !owner) {
        throw new TransferRefusedError(
            'TRANSFER_TARGET_UNKNOWN',
            `Deployment ${req.deploymentId} is not a location Deployment with an I/O bucket`,
        );
    }
    // Only this job's own results, in this Deployment's own I/O bucket.
    const source = parseS3(req.sourceUri);
    const results = `${target.io.outputPrefix.replace(/^\/+|\/+$/g, '')}/results/${req.jobId}/`;
    const path = source?.key.slice(results.length) ?? '';
    if (
        !source ||
        source.bucket !== target.io.bucket ||
        !source.key.startsWith(results) ||
        !SAFE_PATH.test(path) ||
        path.split('/').some((part) => part === '..' || part === '.')
    ) {
        throw new TransferRefusedError(
            'TRANSFER_SOURCE_REFUSED',
            `${req.sourceUri} is not under this job's results in ${d.locationId}`,
        );
    }
    const key = `${TRANSFER_STAGING_ROOT}/${req.tenantId}/${req.jobId}/output/${path}`;
    const copied = await ports.copy({
        sourceBucket: source.bucket,
        sourceKey: source.key,
        bucket: ports.homeBucket,
        key,
        tagging: TRANSFER_TTL_TAG,
        expectedBucketOwner: ports.homeAccount ?? '',
        expectedSourceBucketOwner: owner,
        region: ports.homeRegion,
    });
    const got = await ports.head(ports.homeBucket, key);
    return {
        direction: 'output',
        sourceUri: req.sourceUri,
        targetUri: `s3://${ports.homeBucket}/${key}`,
        sourceLocationId: d.locationId,
        targetLocationId: HOME_LOCATION_ID,
        bytes: got.bytes,
        // S3's SHA-256 of the copy; the worker verifies the full digest the result recorded.
        sha256: copied.sha256 ?? got.sha256 ?? '',
        // The home → region rate; AWS prices most EU region pairs the same both ways.
        estimatedCostUsd: transferCost(got.bytes, target.billing.transferPerGbUsd),
        copiedAt: ports.now().toISOString(),
    };
}

export async function transferInput(req: TransferRequest, ports: BrokerPorts): Promise<TransferRecord> {
    // 1. The recorded decision, read from the job item, never from the caller.
    await decidedRouting(req, ports);
    // 2. The source: only the job's own staging prefix in the home bucket.
    const source = parseS3(req.sourceUri);
    const staging = `${TRANSFER_STAGING_ROOT}/${req.tenantId}/${req.jobId}/`;
    const name = source?.key.slice(staging.length) ?? '';
    if (!source || source.bucket !== ports.homeBucket || !source.key.startsWith(staging) || !SAFE_NAME.test(name)) {
        throw new TransferRefusedError(
            'TRANSFER_SOURCE_REFUSED',
            `${req.sourceUri} is not under this job's transfer prefix`,
        );
    }
    // 3. The target: the Deployment's own location I/O bucket, from the runtime table.
    const view = await ports.readView(req.installationId);
    const d = view?.deployments.find((x) => x.deploymentId === req.deploymentId);
    const target = d?.targetDescriptor;
    const owner = target?.billing.accountId;
    if (!d || !target?.io || d.locationId === HOME_LOCATION_ID || !target.gateway || !owner) {
        throw new TransferRefusedError(
            'TRANSFER_TARGET_UNKNOWN',
            `Deployment ${req.deploymentId} is not a location Deployment with an I/O bucket`,
        );
    }
    const key = `models-io/${req.deploymentId}/${req.jobId}/input/${name}`;
    const src = await ports.head(source.bucket, source.key);
    if (!src.sha256) {
        throw new TransferRefusedError(
            'TRANSFER_CHECKSUM_MISMATCH',
            `${req.sourceUri} carries no SHA-256 checksum to verify the copy against`,
        );
    }
    // 4. The copy and its checksum.
    const copied = await ports.copy({
        sourceBucket: source.bucket,
        sourceKey: source.key,
        bucket: target.io.bucket,
        key,
        tagging: TRANSFER_TTL_TAG,
        expectedBucketOwner: owner,
        region: target.billing.region,
    });
    if (copied.sha256 !== src.sha256) {
        throw new TransferRefusedError(
            'TRANSFER_CHECKSUM_MISMATCH',
            `the copy in ${d.locationId} has checksum ${copied.sha256 ?? 'none'}, not ${src.sha256}`,
        );
    }
    return {
        direction: 'input',
        sourceUri: req.sourceUri,
        targetUri: `s3://${target.io.bucket}/${key}`,
        sourceLocationId: HOME_LOCATION_ID,
        targetLocationId: d.locationId,
        bytes: src.bytes,
        sha256: src.sha256,
        estimatedCostUsd: transferCost(src.bytes, target.billing.transferPerGbUsd),
        copiedAt: ports.now().toISOString(),
    };
}

/** USD for `bytes` at a per-GB rate (decimal GB, as AWS bills); `null` without a rate. */
export function transferCost(bytes: number, perGb: string | undefined): number | null {
    const rate = perGb === undefined ? NaN : Number(perGb);
    if (!Number.isFinite(rate) || rate < 0) return null;
    return Math.round((bytes / 1e9) * rate * 1e6) / 1e6;
}
