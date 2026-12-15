/**
 * Image segmentation on a self-hosted (`internal`) Segment Anything model (SAM 2 or SAM 3)
 * served by the `sam-async`
 * profile.
 *
 * The lifecycle is the image path's (`runtime-image.ts`): route to one of the model's
 * Deployments, pin the job to it before submitting, stage the source image under the
 * Deployment's async-input prefix, submit, park, and poll the pinned Deployment until the
 * endpoint answers. Never another Deployment once one accepted.
 *
 * What is segmentation-specific:
 * - the request is the profile adapter's `image.segment-request.v1`, validated before any
 *   Deployment is chosen;
 * - on completion `result.json` is validated as untrusted, each mask PNG is read from the job's
 *   own result prefix, checked against the SHA-256 the container recorded, and stored as one of
 *   the job's media outputs; the result lists the instances with their scores, boxes and the
 *   stored mask each points at.
 *
 * The model runs behind a scale-to-zero GPU endpoint, so this never waits inline: start and park.
 */

import type { RoutePolicyContext } from "../../application/route-chooser.js";
import { routeContextFor } from "../../infra/route-context.js";
import { createHash } from "node:crypto";

import { Logger } from "@aws-lambda-powertools/logger";
import {
  GetObjectCommand,
  PutObjectCommand,
  S3Client,
} from "@aws-sdk/client-s3";

import {
  SingleHomeRouteChooser,
  type RouteChooser,
  type RouteDecision,
} from "../../application/route-chooser.js";
import {
  GATEWAY_FETCH_MAX_BYTES,
  TRANSFER_STAGING_ROOT,
  TRANSFER_TTL_TAG,
  type TransferRecord,
  type TransferRequest,
} from "../../application/transfer-broker.js";
import { InvokeCommand, LambdaClient } from "@aws-sdk/client-lambda";
import {
  submitPinned,
  type RoutePinStore,
} from "../../application/pinned-route.js";
import {
  AUDIO_MAX_POLL_ATTEMPTS,
  AUDIO_REQUEUE_DELAY_SECONDS,
} from "../../domain/job-deadlines.js";
import type { HandleRouting } from "../../domain/job-routing.js";
import { ModelUnavailableError } from "../../domain/model-unavailable.js";
import {
  readInputImage,
  type InputImageRef,
} from "../../infra/asset-resolver.js";
import { isThrottlingError } from "../../infra/aws-errors.js";
import {
  SageMakerInvocationError,
  SageMakerNotConfiguredError,
  endpointFromTarget,
  parseS3Uri,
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
  recordJobTransfer,
  recordRouteAcceptance,
  type ProviderInvocationHandle,
} from "../../infra/invocation-repository.js";
import { storeMediaArtifact } from "../../infra/job-payload-store.js";
import {
  MAX_MASK_BYTES,
  SAM_ASYNC_PROFILE,
  SegmentContractError,
  buildSegmentRequest,
  parseSegmentResult,
  type SegmentResult,
  type StoredSegmentRequest,
} from "../../infra/profiles/sam-async.js";
import {
  RUNTIME_TABLE_ENV,
  runtimeDescriptors,
  type RuntimeDescriptorClient,
  type RuntimeModelView,
  type TargetDescriptor,
} from "../../infra/runtime-descriptors.js";
import type { HydratedJobPayload } from "../../infra/sqs-client.js";
import { resolveServingInstance, type PricedInstance } from "../../infra/serving-instance.js";
import {
  runProviderTask,
  type ProviderTaskAdapter,
  type TaskStepContext,
} from "./provider-task.js";

const logger = new Logger({ serviceName: "models-runtime-segment" });

/** A self-hosted segmentation the endpoint reported failed, or that broke its contract. */
export class RuntimeSegmentFailedError extends Error {
  readonly statusCode: number;
  constructor(message: string, statusCode = 502) {
    super(message);
    this.name = "RuntimeSegmentFailedError";
    this.statusCode = statusCode;
  }
}

/** The request's own fault: answered 422 and never retried. */
export class RuntimeSegmentRequestError extends Error {
  readonly statusCode = 422;
  constructor(message: string) {
    super(message);
    this.name = "RuntimeSegmentRequestError";
  }
}

// ─── Dependencies (test seam) ────────────────────────────────────────────

export interface RuntimeSegmentDeps {
  descriptors: () => RuntimeDescriptorClient | null;
  chooser: RouteChooser;
  pinStore: (
    payload: Pick<HydratedJobPayload, "tenantId" | "jobId">,
  ) => RoutePinStore;
  /** The tenant's location policy and the locations. */
  routeContext: (
    payload: Pick<HydratedJobPayload, "tenantId">,
  ) => Promise<RoutePolicyContext | undefined>;
  s3: Pick<S3Client, "send">;
  readImage: typeof readInputImage;
  store: typeof storeMediaArtifact;
  /** The transfer broker's copy into a location, and the job's record of it. */
  transfer: (request: TransferRequest) => Promise<TransferRecord>;
  recordTransfer: typeof recordJobTransfer;
  /** The home bucket the broker copies from (`modelctl-transfer/<tenant>/<job>/`). */
  stagingBucket: () => string;
}

/**
 * The tenant's routing context, or none where no model catalog is wired (unit tests): the
 * policy lives in that table.
 */
function defaultRouteContext(
  tenantId: string,
): Promise<RoutePolicyContext | undefined> {
  if (!process.env.MODELS_CATALOG_TABLE_NAME) return Promise.resolve(undefined);
  return routeContextFor(tenantId, runtimeDescriptors());
}

const DEFAULT_DEPS: RuntimeSegmentDeps = {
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
  s3: new S3Client({}),
  routeContext: (payload) => defaultRouteContext(payload.tenantId),
  // Called through, not captured: a module mocked in a test may not define them.
  readImage: (...args) => readInputImage(...args),
  store: (...args) => storeMediaArtifact(...args),
  transfer: (request) => invokeTransferBroker(request),
  recordTransfer: (...args) => recordJobTransfer(...args),
  stagingBucket: () => process.env.PIPELINE_BUCKET ?? "",
};

const lambda = new LambdaClient({});

/** The broker answers `{ok, transfer}` or `{ok: false, code}`; a refusal fails the job. */
async function invokeTransferBroker(
  request: TransferRequest,
): Promise<TransferRecord> {
  const out = await lambda.send(
    new InvokeCommand({
      FunctionName: process.env.MODELS_TRANSFER_BROKER_FUNCTION ?? "",
      InvocationType: "RequestResponse",
      Payload: new TextEncoder().encode(JSON.stringify(request)),
    }),
  );
  const body = JSON.parse(
    new TextDecoder().decode(out.Payload ?? new Uint8Array()),
  ) as
    | { ok: true; transfer: TransferRecord }
    | { ok: false; code: string; message: string }
    | { errorMessage?: string };
  if (out.FunctionError || !("ok" in body)) {
    throw new Error(
      `transfer broker failed: ${JSON.stringify(body).slice(0, 300)}`,
    );
  }
  if (!body.ok)
    throw new RuntimeSegmentRequestError(`${body.code}: ${body.message}`);
  return body.transfer;
}
let deps: RuntimeSegmentDeps = DEFAULT_DEPS;

export function _setRuntimeSegmentDeps(
  overrides: Partial<RuntimeSegmentDeps>,
): void {
  deps = { ...DEFAULT_DEPS, ...overrides };
}

export function _resetRuntimeSegmentDeps(): void {
  deps = DEFAULT_DEPS;
}

// ─── Request ─────────────────────────────────────────────────────────────

type SegmentRequestPayload = StoredSegmentRequest & { image: InputImageRef };

/** Validate the request with stand-in locations: no Deployment is chosen for a bad one. */
function checkRequest(payload: HydratedJobPayload): SegmentRequestPayload {
  const request = payload.requestPayload as unknown as SegmentRequestPayload;
  if (!request?.image)
    throw new RuntimeSegmentRequestError("an input image is required");
  try {
    buildSegmentRequest({
      tenantId: payload.tenantId,
      jobId: payload.jobId,
      request,
      imageUri: "s3://check/source",
      resultPrefix: "s3://check/results/",
    });
  } catch (error) {
    if (error instanceof SegmentContractError)
      throw new RuntimeSegmentRequestError(error.message);
    throw error;
  }
  return request;
}

async function modelView(
  payload: HydratedJobPayload,
): Promise<RuntimeModelView> {
  const client = deps.descriptors();
  if (!client) {
    throw new SageMakerNotConfiguredError(
      `${RUNTIME_TABLE_ENV} is unset, so the runtime segmentation path cannot read the model's ` +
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

async function pinnedTarget(
  payload: HydratedJobPayload,
  handle: ProviderInvocationHandle,
): Promise<TargetDescriptor> {
  const routing = handle.routing;
  if (!routing) {
    throw new RuntimeSegmentFailedError(
      `Inference '${handle.invocationArn}' carries no pinned Deployment; it cannot be resumed.`,
    );
  }
  const view = await modelView(payload);
  const target = view.deployments.find(
    (d) => d.deploymentId === routing.deploymentId,
  )?.targetDescriptor;
  if (!target) {
    throw new RuntimeSegmentFailedError(
      `The job is pinned to Deployment ${routing.deploymentId}, which no longer has a target ` +
        "descriptor; the accepted inference cannot be read.",
    );
  }
  return target;
}

/** Stage the source image under the Deployment's async-input prefix (its role reads only that). */
async function stageSource(
  payload: HydratedJobPayload,
  entry: SageMakerEndpointEntry,
  image: InputImageRef,
): Promise<string> {
  let source: { bytes: Uint8Array; contentType: string };
  try {
    source = await deps.readImage(image, payload.tenantId);
  } catch (error) {
    throw new RuntimeSegmentRequestError(
      error instanceof Error ? error.message : String(error),
    );
  }
  const target = parseS3Uri(
    `${entry.inputPrefix.replace(/\/$/, "")}/sources/${payload.jobId}`,
  );
  await deps.s3.send(
    new PutObjectCommand({
      Bucket: target.bucket,
      Key: target.key,
      Body: source.bytes,
      ContentType: source.contentType,
    }),
  );
  return `s3://${target.bucket}/${target.key}`;
}

/**
 * A source image for a Deployment outside home: staged under home's transfer prefix,
 * then copied into the location by the broker, which checks the job's recorded routing and
 * residency decision first. The transfer is recorded on the job.
 */
async function transferSource(
  payload: HydratedJobPayload,
  decision: RouteDecision,
  image: InputImageRef,
): Promise<string> {
  let source: { bytes: Uint8Array; contentType: string };
  try {
    source = await deps.readImage(image, payload.tenantId);
  } catch (error) {
    throw new RuntimeSegmentRequestError(
      error instanceof Error ? error.message : String(error),
    );
  }
  const bucket = deps.stagingBucket();
  const key = `${TRANSFER_STAGING_ROOT}/${payload.tenantId}/${payload.jobId}/source`;
  await deps.s3.send(
    new PutObjectCommand({
      Bucket: bucket,
      Key: key,
      Body: source.bytes,
      ContentType: source.contentType,
      ChecksumAlgorithm: "SHA256",
      Tagging: TRANSFER_TTL_TAG,
    }),
  );
  const transfer = await deps.transfer({
    tenantId: payload.tenantId,
    jobId: payload.jobId,
    installationId: decision.installationId,
    deploymentId: decision.deployment.deploymentId,
    routingDecisionId: decision.routingDecisionId,
    sourceUri: `s3://${bucket}/${key}`,
  });
  await deps.recordTransfer(
    payload.tenantId,
    payload.jobId,
    decision.routingDecisionId,
    transfer as unknown as Record<string, unknown>,
  );
  return transfer.targetUri;
}

async function submit(
  payload: HydratedJobPayload,
  decision: RouteDecision,
  request: SegmentRequestPayload,
): Promise<ProviderInvocationHandle> {
  const target = decision.target;
  const entry = endpointFromTarget(target);
  const imageUri = entry.gateway
    ? await transferSource(payload, decision, request.image)
    : await stageSource(payload, entry, request.image);
  const submission = await submitAsyncRequest({
    target,
    jobId: payload.jobId,
    logFields: {
      profile: SAM_ASYNC_PROFILE,
      boxes: request.boxes?.length ?? 0,
      points: request.points?.length ?? 0,
    },
    body: (resultPrefix) =>
      buildSegmentRequest({
        tenantId: payload.tenantId,
        jobId: payload.jobId,
        request,
        imageUri,
        resultPrefix,
      }),
  });
  return {
    itemIndex: 0,
    itemId: payload.jobId,
    invocationArn: submission.inferenceId,
    outputS3Uri: submission.outputLocation,
    status: "InProgress",
  };
}

function locationsFor(
  handle: ProviderInvocationHandle,
  entry: SageMakerEndpointEntry,
  jobId: string,
) {
  // SageMaker's ASSIGNED output name, carried on the handle (see audio-processor.ts).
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

type Done = { resultUri: string };
interface Pinned {
  entry: SageMakerEndpointEntry;
  routing: HandleRouting;
}

function task(
  payload: HydratedJobPayload,
  request: SegmentRequestPayload,
  pinned: { current?: Pinned },
): ProviderTaskAdapter<Done, Done> {
  const label = () => pinned.current?.entry.endpointName ?? "(not routed)";
  return {
    name: "sagemaker-async",
    units: 1,
    webhook: "none",
    policy: {
      inlineWaitMs: 0,
      resumeWaitMs: 0,
      backoff: { startMs: 5_000, maxMs: 15_000, growth: 1.5 },
      pollDelaySeconds: AUDIO_REQUEUE_DELAY_SECONDS,
      throttleDelaySeconds: AUDIO_REQUEUE_DELAY_SECONDS,
      maxPickups: AUDIO_MAX_POLL_ATTEMPTS,
      tailReserveMs: 90_000,
    },
    async start() {
      const context = await deps.routeContext(payload);
      const result = await submitPinned({
        chooser: deps.chooser,
        view: await modelView(payload),
        idempotencyKey: payload.jobId,
        store: deps.pinStore(payload),
        submit: (decision) => submit(payload, decision, request),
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
      pinned.current = {
        entry: endpointFromTarget(result.decision.target),
        routing,
      };
      return { state: "started", handle: { ...result.handle, routing } };
    },
    async check(handle) {
      const entry = endpointFromTarget(await pinnedTarget(payload, handle));
      pinned.current = { entry, routing: handle.routing! };
      const poll = await pollAsyncInference(
        locationsFor(handle, entry, payload.jobId),
      );
      if (poll.status === "failed")
        return { state: "failed", reason: poll.reason };
      if (poll.status === "pending")
        return { state: "pending", status: "pending" };
      return { state: "done", result: { resultUri: poll.resultUri } };
    },
    classify: (error) =>
      isThrottlingError(error) ||
      (error instanceof SageMakerInvocationError && error.throttled)
        ? { kind: "throttled" }
        : { kind: "fatal" },
    combine: ([result]) => result!,
    failure: ([first]) =>
      new RuntimeSegmentFailedError(
        `Segmentation failed on '${label()}': ${first!.reason}`,
      ),
    timeout: () =>
      new RuntimeSegmentFailedError(
        `Segmentation did not complete within ${AUDIO_MAX_POLL_ATTEMPTS} polls on '${label()}'.`,
      ),
  };
}

// ─── Result ──────────────────────────────────────────────────────────────

async function readObject(
  bucket: string,
  key: string,
  maxBytes: number,
  entry?: SageMakerEndpointEntry,
): Promise<Buffer> {
  if (entry?.gateway) {
    // Outside home the location's gateway reads its own bucket.
    const fetched = Buffer.from(
      await readTargetObject(entry, bucket, key, maxBytes),
    );
    if (fetched.length > maxBytes) {
      throw new RuntimeSegmentFailedError(
        `s3://${bucket}/${key} exceeds ${maxBytes} bytes`,
      );
    }
    return fetched;
  }
  const response = await deps.s3.send(
    new GetObjectCommand({ Bucket: bucket, Key: key }),
  );
  const length = Number(response.ContentLength ?? 0);
  if (length > maxBytes) {
    throw new RuntimeSegmentFailedError(
      `s3://${bucket}/${key} is ${length} bytes (limit ${maxBytes})`,
    );
  }
  const bytes = Buffer.from(
    (await response.Body?.transformToByteArray()) ?? new Uint8Array(),
  );
  if (bytes.length > maxBytes) {
    throw new RuntimeSegmentFailedError(
      `s3://${bucket}/${key} exceeds ${maxBytes} bytes`,
    );
  }
  return bytes;
}

/**
 * An output too large for the location gateway's `fetch`: the transfer broker
 * copies it into home's transfer prefix, the job records the transfer, and it is read from
 * home. The caller still checks it against the recorded SHA-256 and size.
 */
async function readCopiedHome(
  payload: HydratedJobPayload,
  pinned: Pinned,
  bucket: string,
  key: string,
): Promise<Buffer> {
  const routing = await deps.pinStore(payload).read();
  if (
    !routing ||
    routing.routingDecisionId !== pinned.routing.routingDecisionId
  ) {
    throw new RuntimeSegmentFailedError(
      `job ${payload.jobId} lost its routing before its output`,
    );
  }
  const transfer = await deps.transfer({
    tenantId: payload.tenantId,
    jobId: payload.jobId,
    installationId: routing.installationId,
    deploymentId: routing.deploymentId,
    routingDecisionId: routing.routingDecisionId,
    sourceUri: `s3://${bucket}/${key}`,
    direction: "output",
  });
  await deps.recordTransfer(
    payload.tenantId,
    payload.jobId,
    routing.routingDecisionId,
    transfer as unknown as Record<string, unknown>,
  );
  const home = parseS3Uri(transfer.targetUri);
  return readObject(home.bucket, home.key, MAX_MASK_BYTES);
}

async function readResult(
  resultUri: string,
  entry: SageMakerEndpointEntry,
  jobId: string,
) {
  const expected = `${resultPrefixFor(entry, jobId)}result.json`;
  if (resultUri !== expected) {
    // The acknowledgement is model output; only the job's own result is read.
    throw new RuntimeSegmentFailedError(
      `the endpoint acknowledged ${resultUri}, not ${expected}`,
    );
  }
  const loc = parseS3Uri(expected);
  const raw = await readObject(loc.bucket, loc.key, 1024 * 1024, entry);
  try {
    return parseSegmentResult(
      JSON.parse(raw.toString("utf-8")),
      resultPrefixFor(entry, jobId),
    );
  } catch (error) {
    throw new RuntimeSegmentFailedError(
      `result.json broke the ${SAM_ASYNC_PROFILE} contract: ${
        error instanceof Error ? error.message : String(error)
      }`,
    );
  }
}

export interface RuntimeSegmented {
  /** Set when a pool of instance types served the job: the type to price at. */
  pricedInstance?: PricedInstance;
  result: Record<string, unknown>;
  mediaOutputs: Record<string, unknown>[];
  usage: { images: number; outputs: number; computeSeconds?: number };
}

async function storeMasks(
  payload: HydratedJobPayload,
  request: SegmentRequestPayload,
  result: SegmentResult,
  pinned: Pinned,
  handle: ProviderInvocationHandle,
): Promise<RuntimeSegmented> {
  const serving = await resolveServingInstance(pinned.entry);
  const mediaOutputs: Record<string, unknown>[] = [];
  const instances: Record<string, unknown>[] = [];
  for (const [index, instance] of result.instances.entries()) {
    const mask = instance.mask;
    const bytes =
      pinned.entry.gateway && mask.sizeBytes > GATEWAY_FETCH_MAX_BYTES
        ? await readCopiedHome(payload, pinned, mask.bucket, mask.key)
        : await readObject(mask.bucket, mask.key, MAX_MASK_BYTES, pinned.entry);
    const digest = createHash("sha256").update(bytes).digest("hex");
    if (digest !== mask.sha256 || bytes.length !== mask.sizeBytes) {
      throw new RuntimeSegmentFailedError(
        `${mask.uri} does not match its recorded SHA-256 and size`,
      );
    }
    const stored = await deps.store(
      payload.tenantId,
      payload.jobId,
      `mask-${index}.png`,
      bytes,
      "image/png",
      {
        ...(payload.callerContext?.sessionId
          ? { sessionId: payload.callerContext.sessionId }
          : {}),
        ...(payload.callerContext?.turnId
          ? { turnId: payload.callerContext.turnId }
          : {}),
      },
    );
    const location = stored
      ? {
          s3Bucket: stored.bucket,
          s3Key: stored.key,
          s3Uri: `s3://${stored.bucket}/${stored.key}`,
        }
      : {};
    mediaOutputs.push({
      index,
      ...location,
      contentType: "image/png",
      width: mask.width,
      height: mask.height,
      sizeBytes: bytes.length,
      sha256: mask.sha256,
      role: "mask",
    });
    instances.push({
      index,
      score: instance.score,
      box: instance.box,
      mask: {
        ...location,
        area: mask.area,
        width: mask.width,
        height: mask.height,
      },
    });
  }
  return {
    ...(serving.priced ? { pricedInstance: serving.priced } : {}),
    result: {
      task: "image-segmentation",
      ...(result.family ? { family: result.family } : {}),
      ...(result.mode ? { mode: result.mode } : {}),
      width: result.width,
      height: result.height,
      prompt: {
        ...(request.text ? { text: request.text } : {}),
        boxes: request.boxes?.length ?? 0,
        points: request.points?.length ?? 0,
      },
      instanceCount: instances.length,
      found: result.found,
      instances,
      threshold: result.threshold,
      maskThreshold: result.maskThreshold,
      provenance: result.provenance,
      provider: {
        profile: SAM_ASYNC_PROFILE,
        endpointName: pinned.entry.endpointName,
        inferenceId: handle.invocationArn,
        deploymentId: pinned.routing.deploymentId,
        locationId: pinned.routing.locationId,
        ...(serving.instanceType ? { instanceType: serving.instanceType } : {}),
        ...(pinned.entry.billing.region
          ? { region: pinned.entry.billing.region }
          : {}),
      },
    },
    mediaOutputs,
    usage: {
      images: 1,
      outputs: mediaOutputs.length,
      ...(result.computeSeconds !== undefined
        ? { computeSeconds: result.computeSeconds }
        : {}),
    },
  };
}

export type RuntimeSegmentStep =
  | {
      outcome: "pending";
      providerInvocations: ProviderInvocationHandle[];
      requeueDelaySeconds: number;
    }
  | {
      outcome: "done";
      segmented: RuntimeSegmented;
      providerInvocations: ProviderInvocationHandle[];
    };

/** One pickup of an `image_segmentation` job. */
export async function processRuntimeSegmentStep(
  payload: HydratedJobPayload,
  step: TaskStepContext,
): Promise<RuntimeSegmentStep> {
  const request = checkRequest(payload);
  const pinned: { current?: Pinned } = {};
  const outcome = await runProviderTask(
    task(payload, request, pinned),
    payload,
    step,
  );
  if (outcome.state === "pending") {
    return {
      outcome: "pending",
      providerInvocations: outcome.providerInvocations,
      requeueDelaySeconds: outcome.requeueDelaySeconds,
    };
  }
  const handle = outcome.providerInvocations[0]!;
  const current = pinned.current ?? {
    entry: endpointFromTarget(await pinnedTarget(payload, handle)),
    routing: handle.routing!,
  };
  const result = await readResult(
    outcome.output.resultUri,
    current.entry,
    payload.jobId,
  );
  const segmented = await storeMasks(payload, request, result, current, handle);
  logger.info("Runtime segmentation completed", {
    jobId: payload.jobId,
    endpointName: current.entry.endpointName,
    instances: result.instances.length,
  });
  return {
    outcome: "done",
    segmented,
    providerInvocations: [{ ...handle, status: "Completed" }],
  };
}
