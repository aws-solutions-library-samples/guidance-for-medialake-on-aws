/**
 * POST /models/segment — find and segment every instance of a concept in an image.
 *
 * Served by a self-hosted Segment Anything model (SAM 2 or SAM 3, `sam-async`) on a scale-to-zero SageMaker async
 * endpoint, so it is a job: validate, delegate to the shared enqueue path, render 202 (or the
 * finished job when the caller asked to wait). The enqueue path refuses a model that does not
 * declare `segment` before a job exists.
 *
 * The job's result lists each instance with its score, its box in source-image pixels and the
 * stored PNG mask it points at; the masks are also the job's media outputs. Priced on the
 * model's compute seconds at the instance's hourly rate.
 */

import type { RouteHandler } from "../router.js";
import { jsonResponse, errorResponse } from "@medialake/utilities";
import { enqueueJob } from "../../application/enqueue-job.js";
import { readCallerAttribution } from "./invoke.js";
import {
  deriveIdempotencyKey,
  readIdempotencyKey,
} from "../../application/idempotency.js";
import { SegmentRequestSchema } from "../models.js";
import { getJob } from "../../infra/invocation-repository.js";
import {
  awaitTerminalJob,
  isTerminal,
  parseWaitSeconds,
  renderJob,
} from "../../application/collect-job.js";

export const segment: RouteHandler = async (event, ctx, _params) => {
  const body = event.body ? JSON.parse(event.body) : {};
  const parsed = SegmentRequestSchema.safeParse(body);
  if (!parsed.success) {
    const details = parsed.error.issues.map((i) => ({
      field: i.path.join("."),
      message: i.message,
    }));
    return errorResponse(
      422,
      "VALIDATION_ERROR",
      "Invalid request body",
      undefined,
      details,
    );
  }
  const request = parsed.data;
  const caller = readCallerAttribution(event.headers, body);
  const result = await enqueueJob({
    ctx: {
      tenantId: ctx.tenantId,
      userId: ctx.userId,
      correlationId: ctx.correlationId,
    },
    userId: ctx.userId,
    invocationType: "image_segmentation",
    ...caller,
    model: request.model,
    requestPayload: request.input as unknown as Record<string, unknown>,
    idempotencyKey:
      readIdempotencyKey(event.headers) ??
      deriveIdempotencyKey({
        tenantId: ctx.tenantId,
        invocationType: "image_segmentation",
        ...caller,
        body,
      }),
    estimatedCompletionSeconds: 30,
  });
  const waitSeconds = parseWaitSeconds(request.waitSeconds);
  if (waitSeconds > 0) {
    const found = await getJob(ctx.tenantId, result.jobId);
    if (found) {
      const job = await awaitTerminalJob(
        ctx.tenantId,
        result.jobId,
        waitSeconds,
        found,
      );
      if (isTerminal(job)) return jsonResponse(await renderJob(job));
    }
  }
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
