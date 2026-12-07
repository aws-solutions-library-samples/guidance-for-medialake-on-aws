/**
 * POST /models/batch — async batch inference.
 *
 * Transport only: validate, delegate to the shared enqueue path, render 202.
 * See `application/enqueue-job.ts` — this route, `/generate/image`, `/embed` and
 * the async branch of `/invoke` used to carry four copies of the same sequence.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { enqueueJob } from '../../application/enqueue-job.js';
import { readCallerAttribution } from './invoke.js';
import {
    deriveIdempotencyKey,
    readIdempotencyKey,
} from '../../application/idempotency.js';
import { BatchRequestSchema } from '../models.js';

/** Seconds per input, for the caller's polling hint. */
const SECONDS_PER_INPUT = 5;

export const batch: RouteHandler = async (event, ctx, _params) => {
    const body = event.body ? JSON.parse(event.body) : {};
    const parsed = BatchRequestSchema.safeParse(body);

    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid request body', undefined, details);
    }

    const request = parsed.data;

    // Who is submitting, carried onto the job so the ledger row the worker

    // writes minutes later names them instead of "Unattributed".

    const caller = readCallerAttribution(event.headers, body);


    const result = await enqueueJob({
        ctx: {
            tenantId: ctx.tenantId,
            userId: ctx.userId,
            correlationId: ctx.correlationId,
        },
        userId: ctx.userId,
        invocationType: 'batch',
        ...caller,
        model: request.model,
        requestPayload: {
            inputs: request.inputs,
            config: request.config ?? {},
            prompt: request.prompt ?? null,
        },
        prompt: (request.prompt as never) ?? null,
        idempotencyKey:
            readIdempotencyKey(event.headers) ??
            deriveIdempotencyKey({
                tenantId: ctx.tenantId,
                invocationType: 'batch',
                ...caller,
                body,
            }),
        estimatedCompletionSeconds: request.inputs.length * SECONDS_PER_INPUT,
    });

    return jsonResponse(
        {
            jobId: result.jobId,
            status: result.status,
            statusUrl: result.statusUrl,
            estimatedCompletionSeconds: result.estimatedCompletionSeconds,
        },
        202,
    );
};
