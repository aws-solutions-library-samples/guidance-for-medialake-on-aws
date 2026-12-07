/**
 * POST /models/vision — classify images or detect objects in them.
 *
 * Served by a self-hosted `vision` model (`onnx-vision-lambda`) over `internal-lambda`,
 * synchronously: Lambda answers a classification in about a second once warm. The model's
 * declared task decides the answer's shape: top-k `labels`, or `detections` with boxes in
 * source-image pixels.
 *
 * ## The tenant boundary on images
 *
 * As for `/decide`: the route authorizes the caller for `models:invoke`, the inference
 * function's role holds the `s3:GetObject`, and the caller never reads an image. Every
 * reference must therefore sit under the caller's tenant prefix in the derived bucket
 * (`tenant/{id}/assets/`) or the pipeline bucket (`executions/{id}/`), the two prefixes the
 * function role reads; the same prefixes go to the function, which refuses anything else.
 *
 * ## Cost
 *
 * The function's billed duration at its memory's Lambda rate (`computeSeconds`, priced
 * from the catalog row the way every self-hosted model is), plus `requests`.
 */

import type { RouteHandler } from "../router.js";
import { jsonResponse, errorResponse, newId } from "@medialake/utilities";
import { Logger } from "@aws-lambda-powertools/logger";
import { readCallerAttribution } from "./invoke.js";
import { VisionRequestSchema } from "../models.js";
import {
  resolveModelReference,
  coerceModelReference,
  modelReferenceLabel,
  NotFoundError,
  AllRoutesFailedError,
} from "../../domain/catalog-resolver.js";
import {
  validateModelPolicy,
  ForbiddenError,
} from "../../domain/policy-checker.js";
import { calculateCost } from "../../domain/cost-calculator.js";
import { invokeInternalFunctionMeasured } from "../../infra/internal-lambda.js";
import { getModelPolicy } from "../../infra/catalog-repository.js";
import { writeInvocationRecord } from "../../infra/invocation-repository.js";
import { publishEvent } from "../../infra/event-publisher.js";
import { EVENT_SOURCE, SCHEMA_VERSION } from "../../domain/events.js";
import type { RequestContext as DomainRequestContext } from "../../domain/models.js";
import {
  assertImagesAllowed,
  ImageReferenceNotAllowedError,
} from "./decide.js";

const logger = new Logger({ serviceName: "models-vision" });

const DERIVED_BUCKET = process.env.DERIVED_BUCKET ?? "";
const PIPELINE_BUCKET = process.env.PIPELINE_BUCKET ?? "";

/** The prefixes a tenant's images may be read from (what the function role reads). */
export function visionImagePrefixes(tenantId: string): string[] {
  const prefixes: string[] = [];
  if (DERIVED_BUCKET)
    prefixes.push(`s3://${DERIVED_BUCKET}/tenant/${tenantId}/assets/`);
  if (PIPELINE_BUCKET)
    prefixes.push(`s3://${PIPELINE_BUCKET}/executions/${tenantId}/`);
  return prefixes;
}

/** The function's event (`extensions/images/onnx-vision/1.0.0/src/handler.py`). */
export interface InternalVisionRequest {
  references: string[];
  allowedPrefixes: string[];
  topK?: number;
  threshold?: number;
}

export interface InternalVisionResponse {
  modelId: string;
  task: "image-classification" | "object-detection";
  count: number;
  results: Array<{
    reference: string;
    width: number;
    height: number;
    labels?: Array<{ label: string; score: number }>;
    detections?: Array<{
      label: string;
      score: number;
      box: { x: number; y: number; width: number; height: number };
    }>;
  }>;
}

export const vision: RouteHandler = async (event, ctx, _params) => {
  const startTime = Date.now();
  const invocationId = newId();
  const body = event.body ? JSON.parse(event.body) : {};
  const caller = readCallerAttribution(event.headers, body);
  const parsed = VisionRequestSchema.safeParse(body);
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
  const modelRef = coerceModelReference(request.model);
  const refLabel = modelReferenceLabel(modelRef);
  const domainCtx: DomainRequestContext = {
    tenantId: ctx.tenantId,
    userId: ctx.userId,
    correlationId: ctx.correlationId,
  };
  const images = request.input.images;

  try {
    const resolvedModel = await resolveModelReference(modelRef, domainCtx);
    const aliasId =
      resolvedModel.source?.kind === "alias"
        ? resolvedModel.source.aliasId
        : null;
    const routeIndex =
      resolvedModel.source?.kind === "alias"
        ? resolvedModel.source.routeIndex
        : null;
    if (resolvedModel.status === "removed") {
      return errorResponse(
        410,
        "MODEL_REMOVED",
        `Model '${refLabel}' has been removed`,
      );
    }
    validateModelPolicy(await getModelPolicy(ctx.tenantId), resolvedModel);
    if (!resolvedModel.capabilities.includes("vision")) {
      return errorResponse(
        422,
        "CAPABILITY_NOT_DECLARED",
        `Model '${refLabel}' does not declare the 'vision' capability: it does not ` +
          "classify images or detect objects.",
      );
    }
    if (resolvedModel.transport !== "internal-lambda") {
      return errorResponse(
        422,
        "TRANSPORT_NOT_SUPPORTED",
        `Model '${refLabel}' is served over '${resolvedModel.transport ?? "unknown"}'; ` +
          "/vision is implemented for internal-lambda vision models only.",
      );
    }
    const prefixes = visionImagePrefixes(ctx.tenantId);
    if (prefixes.length === 0) {
      return errorResponse(
        503,
        "CONFIGURATION_ERROR",
        "DERIVED_BUCKET / PIPELINE_BUCKET are unset, so image references cannot be validated.",
      );
    }
    assertImagesAllowed(images, prefixes);

    const payload: InternalVisionRequest = {
      references: images,
      allowedPrefixes: prefixes,
      ...(request.options?.topK !== undefined
        ? { topK: request.options.topK }
        : {}),
      ...(request.options?.threshold !== undefined
        ? { threshold: request.options.threshold }
        : {}),
    };
    const measured = await invokeInternalFunctionMeasured(
      resolvedModel.modelId,
      payload,
    );
    const result = measured.payload as InternalVisionResponse;
    const latencyMs = Date.now() - startTime;
    const usage = {
      requests: 1,
      images: images.length,
      ...(measured.billedSeconds !== undefined
        ? { computeSeconds: measured.billedSeconds }
        : {}),
    };
    const cost = calculateCost(resolvedModel, usage, {
      expected: ["computeSeconds"],
    });

    const record = {
      logicalModelId: resolvedModel.modelId,
      provider: resolvedModel.providerId,
      providerModelId: resolvedModel.providerModelId,
      region: resolvedModel.region,
      aliasId,
      routeIndex,
      invocationType: "vision" as const,
      ...caller,
      latencyMs,
      retryCount: 0,
    };
    await Promise.allSettled([
      writeInvocationRecord({
        tenantId: ctx.tenantId,
        invocationId,
        ...record,
        mode: "sync",
        usage,
        cost: {
          totalCost: cost.totalCost,
          currency: cost.currency,
          appliedRates: cost.appliedRates,
          unpricedUnits: cost.unpricedUnits,
          reason: cost.reason,
        },
        routesTried: [],
        status: "success",
        errorCode: null,
        executedAt: new Date().toISOString(),
      }).catch((err) =>
        logger.error("Failed to write invocation record", {
          error: String(err),
        }),
      ),
      publishEvent({
        source: EVENT_SOURCE,
        detailType: "ModelInvoked",
        schemaVersion: SCHEMA_VERSION,
        tenantId: ctx.tenantId,
        timestamp: new Date().toISOString(),
        invocationId,
        ...record,
        usage,
        cost,
      }).catch((err) =>
        logger.error("Failed to publish ModelInvoked event", {
          error: String(err),
        }),
      ),
    ]);

    return jsonResponse({
      model: resolvedModel.modelId,
      task: result.task,
      results: result.results,
      usage,
      cost: { totalCost: cost.totalCost, currency: cost.currency },
      latencyMs,
      diagnostics: {
        invocationId,
        providerModelId: resolvedModel.providerModelId,
      },
    });
  } catch (error) {
    if (error instanceof NotFoundError)
      return errorResponse(404, error.code, error.message);
    if (error instanceof AllRoutesFailedError)
      return errorResponse(503, error.code, error.message);
    if (error instanceof ForbiddenError)
      return errorResponse(403, error.code, error.message);
    if (error instanceof ImageReferenceNotAllowedError) {
      return errorResponse(403, error.code, error.message);
    }
    const message = String(error);
    if (/VisionRequestError/.test(message)) {
      return errorResponse(
        422,
        "VISION_REQUEST_ERROR",
        message.replace(/^.*VisionRequestError:\s*/, ""),
      );
    }
    logger.error("Vision failed", { error: message, model: refLabel });
    return errorResponse(
      502,
      "PROVIDER_ERROR",
      `Vision failed for model '${refLabel}': ${message}`,
    );
  }
};
