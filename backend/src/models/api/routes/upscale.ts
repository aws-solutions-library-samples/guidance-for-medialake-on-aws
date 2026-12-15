/**
 * POST /models/upscale — enlarge a video or an image with a self-hosted SeedVR2 model.
 *
 * `seedvr-async` runs on a scale-to-zero SageMaker async GPU endpoint and a clip is minutes of
 * GPU time, so this is a job: validate, delegate to the shared enqueue path, render 202 (or the
 * finished job when the caller asked to wait, at most 25 s). The enqueue path refuses a model
 * that does not declare `upscale`, a task it does not serve and a request outside the container's
 * contract before a job exists.
 *
 * The job's result names the stored output (an MP4 that carries the input's audio, when it had
 * any, or a PNG), whether it has audio (`hasAudio`), its size, frame count and duration; the output is also the job's media output. Priced on the model's compute
 * seconds at the instance's hourly rate.
 */

import type { RouteHandler } from "../router.js";
import { jsonResponse, errorResponse } from "@medialake/utilities";
import { enqueueJob } from "../../application/enqueue-job.js";
import { readCallerAttribution } from "./invoke.js";
import {
  deriveIdempotencyKey,
  readIdempotencyKey,
} from "../../application/idempotency.js";
import { UpscaleRequestSchema } from "../models.js";
import { getJob } from "../../infra/invocation-repository.js";
import {
  awaitTerminalJob,
  isTerminal,
  parseWaitSeconds,
  renderJob,
} from "../../application/collect-job.js";

export const upscale: RouteHandler = async (event, ctx, _params) => {
  const body = event.body ? JSON.parse(event.body) : {};
  const parsed = UpscaleRequestSchema.safeParse(body);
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
    invocationType: "media_upscale",
    ...caller,
    model: request.model,
    requestPayload: request.input as unknown as Record<string, unknown>,
    idempotencyKey:
      readIdempotencyKey(event.headers) ??
      deriveIdempotencyKey({
        tenantId: ctx.tenantId,
        invocationType: "media_upscale",
        ...caller,
        body,
      }),
    estimatedCompletionSeconds: 600,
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
