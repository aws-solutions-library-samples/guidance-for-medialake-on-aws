/**
 * Waiting for an async job to finish, and rendering the finished job.
 *
 * Shared by `GET /models/jobs/{jobId}` and the generate routes, which have to
 * answer with the same job shape: a caller that gets its result inline from the
 * submit call and a caller that collects it later should not have to read two
 * different payloads.
 *
 * Why a wait exists at all: an LLM agent has no timer. Told to wait for a job it
 * re-reads as fast as the network allows — observed live, one image generation
 * produced 257 status reads in a single turn and the turn still ended before the
 * image existed, because the agent exhausted its step budget faster than the model
 * could finish. No prompt wording fixes that, so the ability to wait has to be
 * reachable by the caller.
 *
 */

import { getJob } from '../infra/invocation-repository.js';
import { presignPayload } from '../infra/job-payload-store.js';
import { effectiveJobStatus } from '../domain/job-status.js';

/**
 * Longest wait allowed.
 *
 * Under API Gateway's 29-second integration cap: the point of waiting is to
 * return a verdict, and overrunning would hand the caller a bare 504 it cannot
 * tell apart from a broken job.
 */
export const MAX_WAIT_SECONDS = 25;

/** How often to re-read while waiting. */
const POLL_INTERVAL_MS = 1500;

/**
 * Normalise a requested wait, clamping rather than rejecting.
 *
 * A caller asking for longer than the gateway allows wants to wait as long as
 * possible, not to receive a validation error — and an error would only make it
 * retry. Accepts the string form a query parameter arrives as and the number form
 * a JSON body carries.
 */
export function parseWaitSeconds(raw: string | number | undefined): number {
    if (raw === undefined || raw === null || raw === '') return 0;
    const parsed = Number(raw);
    if (!Number.isFinite(parsed) || parsed <= 0) return 0;
    return Math.min(Math.floor(parsed), MAX_WAIT_SECONDS);
}

/**
 * Whether a job has finished.
 *
 * Read through `effectiveJobStatus`, so a job past its deadline counts as
 * finished rather than being waited on until the request itself times out.
 */
export function isTerminal(job: { status?: string }): boolean {
    const { status } = effectiveJobStatus(job as Parameters<typeof effectiveJobStatus>[0]);
    return status === 'succeeded' || status === 'failed';
}

/**
 * Re-read the job until it finishes or the budget runs out.
 *
 * Returns the last read either way: a caller that asked to wait and got a job
 * still running has learned something true, and answering with a timeout error
 * would discard the status it already has.
 */
export async function awaitTerminalJob<T extends { status?: string }>(
    tenantId: string,
    jobId: string,
    waitSeconds: number,
    initial: T,
): Promise<T> {
    if (waitSeconds <= 0 || isTerminal(initial)) return initial;

    const deadline = Date.now() + waitSeconds * 1000;
    let latest = initial;

    while (Date.now() < deadline) {
        const remaining = deadline - Date.now();
        await new Promise((resolve) => setTimeout(resolve, Math.min(POLL_INTERVAL_MS, remaining)));

        const next = await getJob(tenantId, jobId);
        // A job cannot un-exist; a miss here is a read blip, so keep what we have.
        if (!next) break;
        latest = next as unknown as T;
        if (isTerminal(latest)) break;
    }

    return latest;
}

/**
 * Add a short-lived `url` to every media output that names an S3 object.
 *
 * Media outputs carry an S3 location, not the bytes, so without this they are
 * unusable: a caller holding `s3://bucket/key` for a bucket it has no direct grant
 * on can do nothing with it. Signed on read rather than at write time so the URL
 * is always fresh — one minted when the job finished would already have expired.
 *
 * Outputs with no `s3Key` are left untouched: the fal branch records a
 * `providerUrl` alongside its stored copy, and an output that failed to offload has
 * no location to sign.
 */
export async function presignMediaOutputs(
    outputs: Record<string, unknown>[] | null | undefined,
): Promise<Record<string, unknown>[] | null> {
    if (!outputs?.length) return outputs ?? null;

    return Promise.all(
        outputs.map(async (output) => {
            const bucket = output.s3Bucket;
            const key = output.s3Key;
            if (typeof bucket !== 'string' || typeof key !== 'string') return output;

            const signed = await presignPayload({
                bucket,
                key,
                sizeBytes: typeof output.sizeBytes === 'number' ? output.sizeBytes : 0,
                contentType:
                    typeof output.contentType === 'string'
                        ? output.contentType
                        : 'application/octet-stream',
            });

            return { ...output, url: signed.url, urlExpiresAt: signed.expiresAt };
        }),
    );
}

/** A job as callers see it. */
export interface RenderedJob {
    jobId: string;
    status: string;
    [key: string]: unknown;
}

/**
 * Render a job for a caller, presigning anything that needs it.
 *
 * One function rather than one per route, so the inline answer from a submit and
 * the answer from a later collect cannot drift apart.
 */
export async function renderJob(job: {
    jobId: string;
    status?: string;
    deadlineAt: string;
    invocationType?: string;
    logicalModelId?: string;
    provider?: string;
    providerModelId?: string;
    timing?: unknown;
    result?: unknown;
    resultRef?: Parameters<typeof presignPayload>[0] | null;
    mediaOutputs?: Record<string, unknown>[] | null;
    cost?: unknown;
    usage?: unknown;
}): Promise<RenderedJob> {
    const { status, error } = effectiveJobStatus(job as Parameters<typeof effectiveJobStatus>[0]);
    const resultRef = job.resultRef ? await presignPayload(job.resultRef) : undefined;
    const mediaOutputs = await presignMediaOutputs(job.mediaOutputs);

    return {
        jobId: job.jobId,
        status,
        invocationType: job.invocationType,
        logicalModelId: job.logicalModelId,
        provider: job.provider,
        providerModelId: job.providerModelId,
        timing: job.timing,
        // Exactly one of these is present.
        ...(resultRef ? { resultRef } : { result: error ? { error } : job.result }),
        mediaOutputs,
        cost: job.cost,
        // Returned alongside cost because an unpriced model has no cost to read: an
        // internal SageMaker job reports PRICING_UNAVAILABLE by design, so
        // `usage.computeSeconds` is the only signal of what it consumed.
        usage: job.usage ?? null,
        statusUrl: `/v1/models/jobs/${job.jobId}`,
    };
}
