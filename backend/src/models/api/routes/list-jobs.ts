/**
 * GET /models/jobs — list async jobs for the current tenant.
 *
 * Supports cursor-based pagination and optional status filtering.
 *
 */

import type { RouteHandler } from '../router.js';
import { paginatedResponse, errorResponse } from '@medialake/utilities';
import { ListJobsQuerySchema } from '../models.js';
import { listJobs as listJobsFromDb } from '../../infra/invocation-repository.js';
import { effectiveJobStatus } from '../../domain/job-status.js';

export const listJobs: RouteHandler = async (event, ctx, _params) => {
    // Parse and validate query parameters
    const queryParams = event.queryStringParameters ?? {};
    const parsed = ListJobsQuerySchema.safeParse(queryParams);

    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid query parameters', undefined, details);
    }

    const { cursor, pageSize } = parsed.data;

    const result = await listJobsFromDb(ctx.tenantId, {
        limit: pageSize,
        cursor: cursor ?? undefined,
    });

    // Map jobs — the effective-status rule is shared with the single-job read, so
    // the two cannot disagree about whether a job is still running.
    const items = result.items.map((job) => {
        const { status } = effectiveJobStatus(job);

        return {
            jobId: job.jobId,
            status,
            invocationType: job.invocationType,
            logicalModelId: job.logicalModelId,
            provider: job.provider,
            timing: job.timing,
            cost: job.cost,
        };
    });

    return paginatedResponse(items, {
        nextCursor: result.cursor,
        pageSize,
    });
};
