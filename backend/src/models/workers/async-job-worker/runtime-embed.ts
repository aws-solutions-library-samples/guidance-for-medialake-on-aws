/**
 * Asynchronous embeddings on a self-hosted `tei-async` model.
 *
 * One job is one TEI request: every item's text in one `{"inputs": [...]}` body, submitted to
 * the Deployment the route chooser pins (home or a location), polled on SageMaker's output
 * and failure paths, and read back from the output object, which IS TEI's response (there is no
 * separate result file). Outside home both the poll and the read go through the location's
 * gateway, which reads its own bucket.
 *
 * The response is model output: {@link parseTeiResult} checks one vector per item at the width
 * the package's reviewed embedding contract names before anything is stored.
 */

import { Logger } from "@aws-lambda-powertools/logger";
import { GetObjectCommand, S3Client } from "@aws-sdk/client-s3";
import type { RoutePolicyContext } from "../../application/route-chooser.js";
import {
  SingleHomeRouteChooser,
  type RouteChooser,
} from "../../application/route-chooser.js";
import {
  submitPinned,
  type RoutePinStore,
} from "../../application/pinned-route.js";
import type { HandleRouting } from "../../domain/job-routing.js";
import { ModelUnavailableError } from "../../domain/model-unavailable.js";
import type { EmbedItem } from "../../domain/models.js";
import { isThrottlingError } from "../../infra/aws-errors.js";
import {
  SageMakerInvocationError,
  SageMakerNotConfiguredError,
  endpointFromTarget,
  pollAsyncInference,
  readTargetObject,
  resultPrefixFor,
  sagemakerAcceptanceOf,
  submitAsyncRequest,
  type SageMakerEndpointEntry,
  failureLocationFor,
} from "../../infra/drivers/sagemaker-async.js";
import {
  getJobRouting,
  pinJobRoute,
  recordRouteAcceptance,
  type ProviderInvocationHandle,
} from "../../infra/invocation-repository.js";
import {
  TEI_ASYNC_PROFILE,
  TeiContractError,
  buildTeiRequest,
  parseTeiResponse,
} from "../../infra/profiles/tei-async.js";
import { routeContextFor } from "../../infra/route-context.js";
import {
  RUNTIME_TABLE_ENV,
  runtimeDescriptors,
  type RuntimeDescriptorClient,
  type RuntimeModelView,
  type TargetDescriptor,
} from "../../infra/runtime-descriptors.js";
import type { HydratedJobPayload } from "../../infra/sqs-client.js";
import type { ProviderTaskAdapter } from "./provider-task.js";

const logger = new Logger({ serviceName: "models-runtime-embed" });

/** Re-driven every 20 s, at most 90 pickups (30 min): a cold CPU endpoint starts in minutes. */
const REQUEUE_DELAY_SECONDS = 20;
const MAX_PICKUPS = 90;
/** 32 vectors of at most 4096 floats as JSON text, with room to spare. */
const MAX_OUTPUT_BYTES = 4 * 1024 * 1024;

export class RuntimeEmbedFailedError extends Error {
  readonly code = "EMBED_PROVIDER_FAILED";
  readonly statusCode: number;
  constructor(message: string, statusCode = 502) {
    super(message);
    this.name = "RuntimeEmbedFailedError";
    this.statusCode = statusCode;
  }
}

/** The request's own fault (not text, too many items): answered 422 and never retried. */
export class RuntimeEmbedRequestError extends Error {
  readonly code = "EMBED_REQUEST_INVALID";
  readonly statusCode = 422;
  constructor(message: string) {
    super(message);
    this.name = "RuntimeEmbedRequestError";
  }
}

// ─── Dependencies (test seam) ────────────────────────────────────────────

export interface RuntimeEmbedDeps {
  descriptors: () => RuntimeDescriptorClient | null;
  chooser: RouteChooser;
  pinStore: (
    payload: Pick<HydratedJobPayload, "tenantId" | "jobId">,
  ) => RoutePinStore;
  routeContext: (
    payload: Pick<HydratedJobPayload, "tenantId">,
  ) => Promise<RoutePolicyContext | undefined>;
  s3: Pick<S3Client, "send">;
}

const DEFAULT_DEPS: RuntimeEmbedDeps = {
  descriptors: runtimeDescriptors,
  chooser: new SingleHomeRouteChooser(),
  pinStore: (payload) => ({
    read: () => getJobRouting(payload.tenantId, payload.jobId),
    pin: (routing, expectedPrevious) =>
      pinJobRoute(payload.tenantId, payload.jobId, routing, expectedPrevious),
    recordAcceptance: (routingDecisionId, acceptance) =>
      recordRouteAcceptance(
        payload.tenantId,
        payload.jobId,
        routingDecisionId,
        acceptance,
      ),
  }),
  routeContext: (payload) =>
    process.env.MODELS_CATALOG_TABLE_NAME
      ? routeContextFor(payload.tenantId, runtimeDescriptors())
      : Promise.resolve(undefined),
  s3: new S3Client({}),
};

let deps: RuntimeEmbedDeps = DEFAULT_DEPS;

export function _setRuntimeEmbedDeps(
  overrides: Partial<RuntimeEmbedDeps>,
): void {
  deps = { ...DEFAULT_DEPS, ...overrides };
}

export function _resetRuntimeEmbedDeps(): void {
  deps = DEFAULT_DEPS;
}

// ─── The task ────────────────────────────────────────────────────────────

/** Whether an `internal` model is a self-hosted runtime model whose profile this serves. */
export function isRuntimeTeiModel(view: RuntimeModelView): boolean {
  const descriptor = view.model.descriptor;
  return (
    descriptor?.capability === "embed" &&
    descriptor.catalog.source?.profile === TEI_ASYNC_PROFILE
  );
}

async function modelView(
  payload: HydratedJobPayload,
): Promise<RuntimeModelView> {
  const client = deps.descriptors();
  if (!client) {
    throw new SageMakerNotConfiguredError(
      `${RUNTIME_TABLE_ENV} is unset, so the runtime embedding path cannot read the model's ` +
        "runtime descriptor.",
    );
  }
  const view = await client.byProviderModelId(payload.providerModelId);
  if (!view) {
    throw new ModelUnavailableError(
      `Runtime model '${payload.providerModelId}' is not installed`,
      {
        providerModelId: payload.providerModelId,
        blockingStatus: "not_installed",
      },
    );
  }
  return view;
}

/** The width the package's reviewed embedding contract names (catalog sync publishes it too). */
function dimensionOf(view: RuntimeModelView): number {
  const dim = view.model.descriptor?.catalog.embedding?.output_dim;
  if (typeof dim !== "number" || !Number.isInteger(dim) || dim <= 0) {
    throw new RuntimeEmbedFailedError(
      `Runtime model '${view.model.providerModelId}' declares no embedding width`,
    );
  }
  return dim;
}

async function pinnedTarget(
  payload: HydratedJobPayload,
  handle: ProviderInvocationHandle,
): Promise<TargetDescriptor> {
  const routing = handle.routing;
  if (!routing) {
    throw new RuntimeEmbedFailedError(
      `Inference '${handle.invocationArn}' carries no pinned Deployment; it cannot be resumed.`,
    );
  }
  const target = (await modelView(payload)).deployments.find(
    (d) => d.deploymentId === routing.deploymentId,
  )?.targetDescriptor;
  if (!target) {
    throw new RuntimeEmbedFailedError(
      `The job is pinned to Deployment ${routing.deploymentId}, which no longer has a target ` +
        "descriptor; the accepted inference cannot be read.",
    );
  }
  return target;
}

function locationsFor(
  handle: ProviderInvocationHandle,
  entry: SageMakerEndpointEntry,
  jobId: string,
) {
  const assigned = handle.outputS3Uri
    ? handle.outputS3Uri.split("/").pop()
    : "";
  return {
    outputLocation:
      handle.outputS3Uri ||
      `${entry.outputPrefix.replace(/\/$/, "")}/${handle.invocationArn}.out`,
    failureLocation: failureLocationFor(entry.failurePrefix, assigned || `${handle.invocationArn}.out`),
    resultPrefix: resultPrefixFor(entry, jobId),
    ...(entry.gateway ? { gateway: entry.gateway } : {}),
  };
}

function parseS3Uri(uri: string): { bucket: string; key: string } {
  const match = /^s3:\/\/([^/]+)\/(.+)$/.exec(uri);
  if (!match) throw new RuntimeEmbedFailedError(`'${uri}' is not an s3:// URI`);
  return { bucket: match[1]!, key: match[2]! };
}

/** The output object: TEI's response body (through the gateway outside home). */
async function readOutput(
  outputUri: string,
  entry: SageMakerEndpointEntry,
): Promise<unknown> {
  const { bucket, key } = parseS3Uri(outputUri);
  let raw: Buffer;
  if (entry.gateway) {
    raw = Buffer.from(
      await readTargetObject(entry, bucket, key, MAX_OUTPUT_BYTES),
    );
  } else {
    const response = await deps.s3.send(
      new GetObjectCommand({ Bucket: bucket, Key: key }),
    );
    raw = Buffer.from(
      (await response.Body?.transformToByteArray()) ?? new Uint8Array(),
    );
  }
  if (raw.length > MAX_OUTPUT_BYTES) {
    throw new RuntimeEmbedFailedError(
      `${outputUri} exceeds ${MAX_OUTPUT_BYTES} bytes`,
    );
  }
  try {
    return JSON.parse(raw.toString("utf-8"));
  } catch {
    throw new RuntimeEmbedFailedError(`${outputUri} is not JSON`);
  }
}

export interface RuntimeEmbedVectors {
  vectors: number[][];
  dimension: number;
  routing: HandleRouting;
  /** The engine's time for the request (tei-cpu-serving 1.1.0); what the job is priced on. */
  computeSeconds?: number;
}

/**
 * The provider-task adapter for one `tei-async` embedding job. Its result is the checked
 * vectors in item order; the embed processor wraps them in its usual envelope.
 */
export function runtimeTeiEmbedTask(
  payload: HydratedJobPayload,
  items: readonly EmbedItem[],
): ProviderTaskAdapter<RuntimeEmbedVectors, RuntimeEmbedVectors> {
  let request: ReturnType<typeof buildTeiRequest>;
  try {
    request = buildTeiRequest(items);
  } catch (error) {
    if (error instanceof TeiContractError)
      throw new RuntimeEmbedRequestError(error.message);
    throw error;
  }
  let endpoint = "(not routed)";
  return {
    name: "sagemaker-async-embed",
    units: 1,
    webhook: "none",
    policy: {
      inlineWaitMs: 0,
      resumeWaitMs: 0,
      backoff: { startMs: 2_000, maxMs: 10_000, growth: 1.5 },
      pollDelaySeconds: REQUEUE_DELAY_SECONDS,
      throttleDelaySeconds: REQUEUE_DELAY_SECONDS,
      maxPickups: MAX_PICKUPS,
      tailReserveMs: 60_000,
    },
    async start() {
      const context = await deps.routeContext(payload);
      const view = await modelView(payload);
      dimensionOf(view);
      const result = await submitPinned({
        chooser: deps.chooser,
        view,
        idempotencyKey: payload.jobId,
        store: deps.pinStore(payload),
        submit: async (decision) => {
          const submission = await submitAsyncRequest({
            target: decision.target,
            jobId: payload.jobId,
            logFields: { profile: TEI_ASYNC_PROFILE, items: items.length },
            body: () => request,
          });
          return {
            itemIndex: 0,
            itemId: payload.jobId,
            invocationArn: submission.inferenceId,
            outputS3Uri: submission.outputLocation,
            status: "InProgress" as const,
          };
        },
        acceptanceOf: sagemakerAcceptanceOf,
        ...(context ? { context } : {}),
      });
      const routing: HandleRouting = {
        deploymentId: result.routing.deploymentId,
        locationId: result.routing.locationId,
        driverId: result.routing.driverId,
        driverVersion: result.routing.driverVersion,
        routingDecisionId: result.routing.routingDecisionId,
      };
      endpoint = endpointFromTarget(result.decision.target).endpointName;
      return { state: "started", handle: { ...result.handle, routing } };
    },
    async check(handle) {
      const entry = endpointFromTarget(await pinnedTarget(payload, handle));
      endpoint = entry.endpointName;
      const where = locationsFor(handle, entry, payload.jobId);
      const poll = await pollAsyncInference(where);
      if (poll.status === "failed")
        return { state: "failed", reason: poll.reason };
      if (poll.status === "pending")
        return { state: "pending", status: "pending" };
      const dimension = dimensionOf(await modelView(payload));
      let parsed: { vectors: number[][]; computeSeconds?: number };
      try {
        parsed = parseTeiResponse(
          await readOutput(where.outputLocation, entry),
          items.length,
          dimension,
        );
      } catch (error) {
        if (error instanceof TeiContractError) {
          throw new RuntimeEmbedFailedError(
            `The ${TEI_ASYNC_PROFILE} response broke its contract: ${error.message}`,
          );
        }
        throw error;
      }
      logger.info("Runtime embedding completed", {
        jobId: payload.jobId,
        endpointName: entry.endpointName,
        items: items.length,
        dimension,
        computeSeconds: parsed.computeSeconds,
      });
      return {
        state: "done",
        result: {
          vectors: parsed.vectors,
          dimension,
          routing: handle.routing!,
          ...(parsed.computeSeconds !== undefined
            ? { computeSeconds: parsed.computeSeconds }
            : {}),
        },
      };
    },
    classify: (error) =>
      isThrottlingError(error) ||
      (error instanceof SageMakerInvocationError && error.throttled)
        ? { kind: "throttled" }
        : { kind: "fatal" },
    combine: ([result]) => result!,
    failure: ([first]) =>
      new RuntimeEmbedFailedError(
        `Embedding failed on '${endpoint}': ${first!.reason}`,
      ),
    timeout: () =>
      new RuntimeEmbedFailedError(
        `Embedding did not complete within ${MAX_PICKUPS} polls on '${endpoint}'.`,
      ),
  };
}
