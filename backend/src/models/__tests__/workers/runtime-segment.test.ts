/**
 * Tests for self-hosted image segmentation (`internal` + `sam-async`, SAM 3).
 *
 * The lifecycle is the image path's (routed, pinned before submit, parked, polled on the
 * pinned Deployment); these cover what is segmentation-specific: the request contract, the
 * staged source image, each mask read only from the job's own result prefix and checked
 * against its recorded SHA-256, and the instances the job answers.
 */

import { createHash } from "node:crypto";

import { GetObjectCommand, PutObjectCommand } from "@aws-sdk/client-s3";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DescribeEndpointCommand, SageMakerClient } from "@aws-sdk/client-sagemaker";
import { mockClient } from "aws-sdk-client-mock";
import { resetServingInstanceCache } from "../../infra/serving-instance.js";

import type {
  JobRouting,
  RoutePinStore,
} from "../../application/pinned-route.js";
import type {
  RuntimeDescriptorClient,
  RuntimeModelView,
} from "../../infra/runtime-descriptors.js";
import type { HydratedJobPayload } from "../../infra/sqs-client.js";
import { singleTypeFixtureView } from "../infra/runtime-fixture.js";

const submitAsyncRequest = vi.hoisted(() => vi.fn());
const pollAsyncInference = vi.hoisted(() => vi.fn());
const readTargetObject = vi.hoisted(() => vi.fn());

vi.mock("../../infra/drivers/sagemaker-async.js", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../infra/drivers/sagemaker-async.js")
  >()),
  submitAsyncRequest,
  pollAsyncInference,
  readTargetObject,
}));

const {
  processRuntimeSegmentStep,
  _setRuntimeSegmentDeps,
  _resetRuntimeSegmentDeps,
  RuntimeSegmentFailedError,
  RuntimeSegmentRequestError,
} = await import("../../workers/async-job-worker/runtime-segment.js");
const { deadlineMsFor, AUDIO_MAX_POLL_ATTEMPTS, AUDIO_REQUEUE_DELAY_SECONDS } =
  await import("../../domain/job-deadlines.js");

const MODEL = "huggingface/facebook/sam3#default";
const DEPLOYMENT = "01JC8ZK00000000000000000FX";
const ROOT = "s3://b/runtime/hf-flux/";
const RESULTS = `${ROOT}async-output/results/job-1/`;


// A pooled Deployment lists two instance types; SageMaker serves from the second.
let pooledDeployment = false;
const sagemakerMock = mockClient(SageMakerClient);
function poolBilling<T extends Record<string, string | undefined>>(billing: T): T {
  return pooledDeployment
    ? { ...billing, instanceType: "ml.p5.4xlarge", instanceTypes: "ml.p5.4xlarge,ml.p4de.24xlarge" }
    : billing;
}
function servedByPool() {
  pooledDeployment = true;
  resetServingInstanceCache();
  sagemakerMock.reset();
  sagemakerMock.on(DescribeEndpointCommand).resolves({
    ProductionVariants: [
      {
        VariantName: 'AllTraffic',
        InstancePools: [
          { InstanceType: "ml.p5.4xlarge", CurrentInstanceCount: 0 },
          { InstanceType: "ml.p4de.24xlarge", CurrentInstanceCount: 1 },
        ],
      },
    ],
  });
}
afterEach(() => {
  pooledDeployment = false;
  sagemakerMock.reset();
  resetServingInstanceCache();
});

function view(): RuntimeModelView {
  const base = singleTypeFixtureView();
  const d = base.deployments[0]!;
  return {
    model: { ...base.model, providerModelId: MODEL },
    deployments: [
      {
        ...d,
        deploymentId: DEPLOYMENT,
        targetDescriptor: {
          ...d.targetDescriptor!,
          deploymentId: DEPLOYMENT,
          endpointName: "ml-dev-hf-flux",
          billing: poolBilling(d.targetDescriptor!.billing),
          io: {
            bucket: "b",
            inputPrefix: "runtime/hf-flux/async-input",
            outputPrefix: "runtime/hf-flux/async-output",
            failurePrefix: "runtime/hf-flux/async-failure",
          },
        },
      },
    ],
  } as RuntimeModelView;
}

class FakeStore implements RoutePinStore {
  routing: JobRouting | null = null;
  async read() {
    return this.routing;
  }
  async pin(routing: JobRouting) {
    this.routing ??= { ...routing };
    return this.routing;
  }
  async recordAcceptance(
    id: string,
    acceptance: "accepted" | "ambiguous" | "not_accepted",
  ) {
    if (this.routing?.routingDecisionId !== id) return false;
    this.routing = { ...this.routing, acceptance };
    return true;
  }
}

const PNG = Buffer.from("not-really-a-png-but-bytes");
const PNG_SHA = createHash("sha256").update(PNG).digest("hex");

let objects: Map<string, Buffer>;
let puts: { bucket: string; key: string; type?: string }[];
let stored: { name: string; bytes: Buffer }[];
let readImage: ReturnType<typeof vi.fn>;

function fakeS3() {
  return {
    send: vi.fn(async (command: unknown) => {
      if (command instanceof PutObjectCommand) {
        const { Bucket, Key, ContentType } = command.input;
        puts.push({ bucket: Bucket!, key: Key!, type: ContentType });
        return {};
      }
      if (command instanceof GetObjectCommand) {
        const body = objects.get(
          `s3://${command.input.Bucket}/${command.input.Key}`,
        );
        if (!body)
          throw Object.assign(new Error("NoSuchKey"), { name: "NoSuchKey" });
        return {
          ContentLength: body.length,
          Body: { transformToByteArray: async () => new Uint8Array(body) },
        };
      }
      throw new Error("unexpected command");
    }),
  };
}

function payload(
  request: Record<string, unknown> = {
    image: { kind: "asset", assetId: "a-1" },
    text: "dog",
  },
): HydratedJobPayload {
  return {
    jobId: "job-1",
    tenantId: "t-1",
    userId: "u-1",
    provider: "internal",
    providerModelId: MODEL,
    invocationType: "image_segmentation",
    requestPayload: request,
  } as unknown as HydratedJobPayload;
}

const HANDLE = {
  itemIndex: 0,
  itemId: "job-1",
  invocationArn: "inf-1",
  outputS3Uri: `${ROOT}async-output/assigned-9.out`,
  status: "InProgress" as const,
  routing: {
    deploymentId: DEPLOYMENT,
    locationId: "home",
    driverId: "sagemaker-async",
    driverVersion: "1.0.0",
    routingDecisionId: "rd-1",
  },
};

function resultJson(mask: Record<string, unknown> = {}) {
  return Buffer.from(
    JSON.stringify({
      schema: "image.segment-result.v1",
      width: 64,
      height: 48,
      instances: [
        {
          score: 0.91,
          box: { x: 2, y: 3, width: 20, height: 10 },
          mask: {
            uri: `${RESULTS}masks/0.png`,
            contentType: "image/png",
            width: 64,
            height: 48,
            area: 180,
            sizeBytes: PNG.length,
            sha256: PNG_SHA,
            ...mask,
          },
        },
      ],
      found: 1,
      threshold: 0.5,
      maskThreshold: 0.5,
      computeSeconds: 0.8,
      provenance: { image: "sam-serving@1.0.0" },
    }),
  );
}

beforeEach(() => {
  submitAsyncRequest.mockReset();
  pollAsyncInference.mockReset();
  objects = new Map();
  puts = [];
  stored = [];
  readImage = vi.fn(async () => ({
    bytes: new Uint8Array([1, 2, 3]),
    contentType: "image/jpeg",
  }));
  const store = new FakeStore();
  _setRuntimeSegmentDeps({
    descriptors: () =>
      ({
        byProviderModelId: async (id: string) => (id === MODEL ? view() : null),
      }) as unknown as RuntimeDescriptorClient,
    pinStore: () => store,
    s3: fakeS3() as never,
    readImage: readImage as never,
    store: (async (_t: string, _j: string, name: string, bytes: Buffer) => {
      stored.push({ name, bytes });
      return { bucket: "media", key: `jobs/job-1/${name}` };
    }) as never,
  });
  submitAsyncRequest.mockResolvedValue({
    inferenceId: "inf-1",
    outputLocation: HANDLE.outputS3Uri,
    failureLocation: `${ROOT}async-failure/assigned-9.out`,
    resultPrefix: RESULTS,
    endpointName: "ml-dev-hf-flux",
  });
});

afterEach(() => _resetRuntimeSegmentDeps());

const STEP = { providerInvocations: [], pollAttempts: 0, remainingMs: 600_000 };

describe("the first pickup", () => {
  it("stages the source and submits the segment contract, then parks", async () => {
    const outcome = await processRuntimeSegmentStep(
      payload({
        image: { kind: "asset", assetId: "a-1" },
        text: "dog",
        boxes: [{ x: 1, y: 1, width: 5, height: 5, label: "negative" }],
        options: { maxInstances: 10 },
      }),
      STEP,
    );
    expect(outcome.outcome).toBe("pending");
    expect(readImage).toHaveBeenCalledWith(
      { kind: "asset", assetId: "a-1" },
      "t-1",
    );
    expect(puts).toEqual([
      {
        bucket: "b",
        key: "runtime/hf-flux/async-input/sources/job-1",
        type: "image/jpeg",
      },
    ]);
    const call = submitAsyncRequest.mock.calls[0]![0];
    expect(call.target.deploymentId).toBe(DEPLOYMENT);
    expect(call.body(RESULTS)).toEqual({
      schema: "image.segment-request.v1",
      tenantId: "t-1",
      jobId: "job-1",
      input: {
        imageUri: "s3://b/runtime/hf-flux/async-input/sources/job-1",
        text: "dog",
        boxes: [{ x: 1, y: 1, width: 5, height: 5, label: "negative" }],
      },
      options: { maxInstances: 10 },
      output: { resultPrefix: RESULTS },
    });
  });

  it("refuses a request with no image, or a bad one, before any Deployment is chosen", async () => {
    await expect(
      processRuntimeSegmentStep(payload({ text: "dog" }), STEP),
    ).rejects.toBeInstanceOf(RuntimeSegmentRequestError);
    await expect(
      processRuntimeSegmentStep(
        payload({
          image: { kind: "asset", assetId: "a-1" },
          options: { steps: 4 },
        }),
        STEP,
      ),
    ).rejects.toBeInstanceOf(RuntimeSegmentRequestError);
    expect(submitAsyncRequest).not.toHaveBeenCalled();
  });

  it("takes the SageMaker deadline", () => {
    expect(deadlineMsFor("image_segmentation", "internal")).toBeGreaterThan(
      AUDIO_MAX_POLL_ATTEMPTS * AUDIO_REQUEUE_DELAY_SECONDS * 1000,
    );
  });
});

describe("a later pickup", () => {
  const later = {
    providerInvocations: [HANDLE],
    pollAttempts: 3,
    remainingMs: 600_000,
  };

  it("stays pending while the endpoint works", async () => {
    pollAsyncInference.mockResolvedValue({ status: "pending" });
    const outcome = await processRuntimeSegmentStep(payload(), later);
    expect(outcome.outcome).toBe("pending");
    expect(submitAsyncRequest).not.toHaveBeenCalled();
  });

  it("stores each mask after checking it, and answers the instances", async () => {
    pollAsyncInference.mockResolvedValue({
      status: "succeeded",
      resultUri: `${RESULTS}result.json`,
    });
    objects.set(`${RESULTS}result.json`, resultJson());
    objects.set(`${RESULTS}masks/0.png`, PNG);
    const outcome = await processRuntimeSegmentStep(payload(), later);
    expect(outcome.outcome).toBe("done");
    if (outcome.outcome !== "done") return;
    expect(stored).toEqual([{ name: "mask-0.png", bytes: PNG }]);
    expect(outcome.segmented.usage).toEqual({
      images: 1,
      outputs: 1,
      computeSeconds: 0.8,
    });
    expect(outcome.segmented.result).toMatchObject({
      task: "image-segmentation",
      width: 64,
      height: 48,
      prompt: { text: "dog", boxes: 0 },
      instanceCount: 1,
      instances: [
        {
          score: 0.91,
          box: { x: 2, y: 3, width: 20, height: 10 },
          mask: { s3Uri: "s3://media/jobs/job-1/mask-0.png", area: 180 },
        },
      ],
      provider: { profile: "sam-async", deploymentId: DEPLOYMENT },
    });
    expect(outcome.segmented.mediaOutputs[0]).toMatchObject({
      role: "mask",
      sha256: PNG_SHA,
    });
  });

  it("reports and prices the pool that served a pooled Deployment", async () => {
    servedByPool();
    pollAsyncInference.mockResolvedValue({
      status: "succeeded",
      resultUri: `${RESULTS}result.json`,
    });
    objects.set(`${RESULTS}result.json`, resultJson());
    objects.set(`${RESULTS}masks/0.png`, PNG);
    const outcome = await processRuntimeSegmentStep(payload(), later);
    if (outcome.outcome !== "done") throw new Error("expected done");
    expect(outcome.segmented.result).toMatchObject({
      provider: { instanceType: "ml.p4de.24xlarge" },
    });
    expect(outcome.segmented.pricedInstance).toMatchObject({
      instanceType: "ml.p4de.24xlarge",
    });
  });

  it("refuses a mask whose bytes do not match result.json", async () => {
    pollAsyncInference.mockResolvedValue({
      status: "succeeded",
      resultUri: `${RESULTS}result.json`,
    });
    objects.set(`${RESULTS}result.json`, resultJson());
    objects.set(`${RESULTS}masks/0.png`, Buffer.from("tampered"));
    await expect(
      processRuntimeSegmentStep(payload(), later),
    ).rejects.toBeInstanceOf(RuntimeSegmentFailedError);
    expect(stored).toEqual([]);
  });

  it("refuses a result naming a mask outside the job prefix", async () => {
    pollAsyncInference.mockResolvedValue({
      status: "succeeded",
      resultUri: `${RESULTS}result.json`,
    });
    objects.set(
      `${RESULTS}result.json`,
      resultJson({ uri: "s3://b/elsewhere/masks/0.png" }),
    );
    await expect(processRuntimeSegmentStep(payload(), later)).rejects.toThrow(
      "result prefix",
    );
  });
});
