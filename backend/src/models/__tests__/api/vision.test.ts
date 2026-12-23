/**
 * The vision capability: catalog rows, capability derivation, the image boundary
 * and the route against a fake inference function.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";

const invokeInternalFunctionMeasured = vi.hoisted(() => vi.fn());
const resolveModelReference = vi.hoisted(() => vi.fn());

vi.mock("../../infra/internal-lambda.js", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../infra/internal-lambda.js")>()),
  invokeInternalFunctionMeasured,
}));
vi.mock("../../domain/catalog-resolver.js", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../domain/catalog-resolver.js")
  >()),
  resolveModelReference,
}));
vi.mock("../../infra/catalog-repository.js", () => ({
  getModelPolicy: vi.fn(async () => null),
}));
vi.mock("../../infra/invocation-repository.js", () => ({
  writeInvocationRecord: vi.fn(async () => undefined),
}));
vi.mock("../../infra/event-publisher.js", () => ({
  publishEvent: vi.fn(async () => undefined),
}));

const ROW = {
  providerId: "internal",
  tenantId: "t",
  providerModelId: "huggingface/onnx-community/rtdetr_v2_r18vd-ONNX#default",
  modelName: "rtdetr",
  providerName: "Media Lake (Self-hosted)",
  region: "",
  inputModalities: ["image"],
  outputModalities: ["labels"],
  responseStreamingSupported: false,
  inferenceTypesSupported: ["ON_DEMAND"],
  status: "active" as const,
  lastSyncedAt: "",
  transport: "internal-lambda" as const,
};

describe("vision catalog rows", () => {
  it("declare the vision capability by their spec, nothing else does", async () => {
    const { deriveCapabilities } =
      await import("../../domain/catalog-resolver.js");
    const { syncInternalVisionModels } =
      await import("../../workers/catalog-sync/sync-internal-vision.js");
    const [row] = syncInternalVisionModels("t", [
      {
        modelId: ROW.providerModelId,
        version: "abc",
        vision: {
          task: "object-detection",
          numLabels: 80,
          modelVersion: "abc",
        },
      },
    ]);
    expect(row).toMatchObject({
      inputModalities: ["image"],
      outputModalities: ["labels"],
      transport: "internal-lambda",
    });
    expect(deriveCapabilities(row!)).toEqual(["vision"]);
    expect(deriveCapabilities(ROW)).not.toContain("vision");
  });
});

describe("/vision", () => {
  beforeEach(() => {
    vi.resetModules();
    invokeInternalFunctionMeasured.mockReset();
    resolveModelReference.mockReset();
    process.env.DERIVED_BUCKET = "derived";
    process.env.PIPELINE_BUCKET = "pipeline";
  });

  const ctx = { tenantId: "acme", userId: "u", correlationId: "c" } as never;
  const call = async (body: unknown) => {
    const { vision } = await import("../../api/routes/vision.js");
    return vision(
      { body: JSON.stringify(body), headers: {} } as never,
      ctx,
      {} as never,
    );
  };
  const resolved = (over: Record<string, unknown> = {}) => ({
    modelId: `internal/${ROW.providerModelId}`,
    providerId: "internal",
    providerModelId: ROW.providerModelId,
    region: "",
    status: "active",
    capabilities: ["vision"],
    transport: "internal-lambda",
    metadata: { pricing: { perComputeSecond: 0.00005 } },
    ...over,
  });
  const IMG = "s3://pipeline/executions/acme/p/e/nodes/n/artifacts/a.png";

  it("reads the tenant prefixes the function role reads", async () => {
    const { visionImagePrefixes } = await import("../../api/routes/vision.js");
    expect(visionImagePrefixes("acme")).toEqual([
      "s3://derived/tenant/acme/assets/",
      "s3://pipeline/executions/acme/",
    ]);
  });

  it("detects objects and prices the billed duration", async () => {
    resolveModelReference.mockResolvedValue(resolved());
    invokeInternalFunctionMeasured.mockResolvedValue({
      billedSeconds: 2,
      payload: {
        modelId: "m",
        task: "object-detection",
        count: 1,
        results: [
          {
            reference: IMG,
            width: 10,
            height: 10,
            detections: [
              {
                label: "dog",
                score: 0.9,
                box: { x: 1, y: 1, width: 5, height: 5 },
              },
            ],
          },
        ],
      },
    });
    const res = await call({
      model: ROW.providerModelId,
      input: { images: [IMG] },
      options: { threshold: 0.4 },
    });
    expect(res.statusCode).toBe(200);
    const body = JSON.parse(res.body).data;
    expect(body.task).toBe("object-detection");
    expect(body.results[0].detections[0].label).toBe("dog");
    expect(body.cost.totalCost).toBeCloseTo(0.0001, 8);
    const [, payload] = invokeInternalFunctionMeasured.mock.calls[0]!;
    expect(payload).toEqual({
      references: [IMG],
      allowedPrefixes: [
        "s3://derived/tenant/acme/assets/",
        "s3://pipeline/executions/acme/",
      ],
      threshold: 0.4,
    });
  });

  it("accepts the callerContext a pipeline node sends", async () => {
    resolveModelReference.mockResolvedValue(resolved());
    invokeInternalFunctionMeasured.mockResolvedValue({
      billedSeconds: 1,
      payload: { modelId: "m", task: "object-detection", count: 0, results: [] },
    });
    const res = await call({
      model: ROW.providerModelId,
      input: { images: [IMG] },
      callerContext: { pipelineId: "p-1", executionId: "exec-1", nodeId: "n-1" },
    });
    expect(res.statusCode).toBe(200);
    expect(invokeInternalFunctionMeasured).toHaveBeenCalledTimes(1);
  });

  it("still refuses an unknown top-level field", async () => {
    const res = await call({
      model: "m",
      input: { images: [IMG] },
      callerContext: { executionId: "exec-1" },
      surprise: true,
    });
    expect(res.statusCode).toBe(422);
    expect(JSON.parse(res.body).error.code).toBe("VALIDATION_ERROR");
    expect(invokeInternalFunctionMeasured).not.toHaveBeenCalled();
  });

  it("still refuses an unknown field inside input", async () => {
    const res = await call({ model: "m", input: { images: [IMG], extra: 1 } });
    expect(res.statusCode).toBe(422);
  });

  it("refuses another tenant's image before invoking", async () => {
    resolveModelReference.mockResolvedValue(resolved());
    const res = await call({
      model: "m",
      input: { images: ["s3://pipeline/executions/other/x.png"] },
    });
    expect(res.statusCode).toBe(403);
    expect(invokeInternalFunctionMeasured).not.toHaveBeenCalled();
  });

  it("refuses a model without the vision capability", async () => {
    resolveModelReference.mockResolvedValue(
      resolved({ capabilities: ["chat"] }),
    );
    const res = await call({ model: "m", input: { images: [IMG] } });
    expect(res.statusCode).toBe(422);
    expect(JSON.parse(res.body).error.code).toBe("CAPABILITY_NOT_DECLARED");
  });

  it("surfaces the function's request error as 422", async () => {
    resolveModelReference.mockResolvedValue(resolved());
    invokeInternalFunctionMeasured.mockRejectedValue(
      new Error("VisionRequestError: the image cannot be decoded"),
    );
    const res = await call({ model: "m", input: { images: [IMG] } });
    expect(res.statusCode).toBe(422);
  });
});
