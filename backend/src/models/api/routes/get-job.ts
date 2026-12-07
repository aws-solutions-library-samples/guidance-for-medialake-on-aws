/**
 * GET /models/jobs/{jobId} — get async job status and result.
 *
 * Returns the current status, timing, and the result once there is one. The result
 * comes back in ONE of two shapes:
 *
 *   `result`    — inline, for the common case.
 *   `resultRef` — `{url, expiresAt, sizeBytes}`, a short-lived presigned download,
 *                 when the payload was too large to store in the job record.
 *
 * Two shapes rather than always returning a reference: a chat response is usually
 * a few kilobytes, and forcing every caller through a second S3 round trip to
 * collect it would be waste. Two shapes rather than always inline: DynamoDB caps
 * an item at 400 KB and API Gateway a response at 10 MB, so "always inline" is not
 * available for a contract-enforced structured output or a long segment array.
 *
 * Note on authorization: reads are scoped to the TENANT, not to the user who
 * submitted the job, so any user in the tenant can read any job's output. That is
 * deliberate — jobs are created by pipelines and services on users' behalf, and
 * owner-scoping would make those results invisible to the people who need them.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { getJob } from '../../infra/invocation-repository.js';
import {
    awaitTerminalJob,
    parseWaitSeconds,
    renderJob,
} from '../../application/collect-job.js';

export const getJob_: RouteHandler = async (event, ctx, params) => {
    const jobId = params.jobId;
    if (!jobId) {
        return errorResponse(400, 'VALIDATION_ERROR', 'jobId parameter is required');
    }

    const found = await getJob(ctx.tenantId, jobId);
    if (!found) {
        return errorResponse(404, 'NOT_FOUND', `Job '${jobId}' not found`);
    }

    // Optional bounded wait, so a caller that cannot sleep does not have to spin.
    // See application/collect-job.ts for why this exists.
    const job = await awaitTerminalJob(
        ctx.tenantId,
        jobId,
        parseWaitSeconds(event.queryStringParameters?.waitSeconds),
        found,
    );

    return jsonResponse(await renderJob(job));
};

// Re-export with the name expected by the router
export { getJob_ as getJob };
