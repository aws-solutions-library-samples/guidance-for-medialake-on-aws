/**
 * Chat on a self-hosted LLM (`internal` + `vllm-async`): one request per job on the
 * pinned Deployment, parked while the GPU scales from zero, the answer read back and checked,
 * and returned in the chat `/invoke` shape.
 */

import { GetObjectCommand } from "@aws-sdk/client-s3";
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
import { normalizeCompileResult } from "../../domain/prompt-ir.js";
import { singleTypeFixtureView } from "../infra/runtime-fixture.js";

const submitAsyncRequest = vi.hoisted(() => vi.fn());
const pollAsyncInference = vi.hoisted(() => vi.fn());

vi.mock("../../infra/invocation-repository.js", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../infra/invocation-repository.js")
  >()),
  markProcessing: vi.fn(async () => undefined),
}));

vi.mock("../../infra/drivers/sagemaker-async.js", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../infra/drivers/sagemaker-async.js")
  >()),
  submitAsyncRequest,
  pollAsyncInference,
}));

const {
  processRuntimeTextStep,
  textGenerationResponse,
  _setRuntimeTextDeps,
  _resetRuntimeTextDeps,
  RuntimeTextRequestError,
} = await import("../../workers/async-job-worker/runtime-text.js");

const MODEL = "huggingface/Qwen/Qwen2.5-7B-Instruct#default";
const DEPLOYMENT = "01JC8ZK00000000000000000QW";
const OUT = "s3://b/runtime/hf-qwen/async-output/assigned-1.out";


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

function view(profile = "vllm-async"): RuntimeModelView {
  const base = singleTypeFixtureView();
  const d = base.deployments[0]!;
  const descriptor = base.model.descriptor!;
  return {
    model: {
      ...base.model,
      providerModelId: MODEL,
      descriptor: {
        ...descriptor,
        capability: "text",
        catalog: {
          ...descriptor.catalog,
          text: {
            context_length: 32768,
            max_model_len: 16384,
            max_output_tokens: 4096,
          },
          source: { ...(descriptor.catalog.source ?? {}), profile },
        },
      },
    },
    deployments: [
      {
        ...d,
        deploymentId: DEPLOYMENT,
        targetDescriptor: {
          ...d.targetDescriptor!,
          deploymentId: DEPLOYMENT,
          endpointName: "ml-dev-hf-qwen",
          billing: poolBilling(d.targetDescriptor!.billing),
          io: {
            bucket: "b",
            inputPrefix: "runtime/hf-qwen/async-input",
            outputPrefix: "runtime/hf-qwen/async-output",
            failurePrefix: "runtime/hf-qwen/async-failure",
          },
        },
      },
    ],
  } as unknown as RuntimeModelView;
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

let objects: Map<string, string>;
let current: RuntimeModelView;

function payload(request: Record<string, unknown>): HydratedJobPayload {
  return {
    jobId: "job-1",
    tenantId: "t-1",
    userId: "u-1",
    logicalModelId: "qwen",
    aliasId: null,
    routeIndex: null,
    provider: "internal",
    providerModelId: MODEL,
    region: "",
    invocationType: "text_generation",
    requestPayload: { request, caller: {} },
  } as unknown as HydratedJobPayload;
}

const chat = {
  model: { providerId: "internal", modelId: MODEL },
  mode: "chat",
  input: {
    messages: [{ role: "user", content: "Capital of France?" }],
    maxTokens: 50,
    temperature: 0,
  },
};

const step = (providerInvocations: never[] = [], pollAttempts = 0) => ({
  providerInvocations,
  pollAttempts,
  remainingMs: 600_000,
});

beforeEach(() => {
  submitAsyncRequest.mockReset();
  pollAsyncInference.mockReset();
  objects = new Map();
  current = view();
  const store = new FakeStore();
  _setRuntimeTextDeps({
    descriptors: () =>
      ({
        byProviderModelId: async (id: string) =>
          id === MODEL ? current : null,
      }) as unknown as RuntimeDescriptorClient,
    pinStore: () => store,
    routeContext: async () => undefined,
    s3: {
      send: vi.fn(async (command: unknown) => {
        if (!(command instanceof GetObjectCommand))
          throw new Error("unexpected");
        const body = objects.get(
          `s3://${command.input.Bucket}/${command.input.Key}`,
        );
        if (body === undefined) throw new Error("NoSuchKey");
        return {
          Body: {
            transformToByteArray: async () => new TextEncoder().encode(body),
          },
        };
      }),
    } as never,
  });
  submitAsyncRequest.mockImplementation(
    async (params: { body: (p: string) => unknown }) => {
      expect(params.body("ignored")).toEqual({
        messages: [{ role: "user", content: "Capital of France?" }],
        max_tokens: 50,
        temperature: 0,
      });
      return {
        inferenceId: "inf-1",
        outputLocation: OUT,
        failureLocation: "s3://b/runtime/hf-qwen/async-failure/assigned-1.out",
        resultPrefix: "s3://b/x/",
        endpointName: "ml-dev-hf-qwen",
      };
    },
  );
});

afterEach(() => _resetRuntimeTextDeps());

describe("a vllm-async text-generation job", () => {
  it("submits once, parks, then returns the checked answer in the chat shape", async () => {
    const first = await processRuntimeTextStep(payload(chat), step());
    expect(first.outcome).toBe("pending");
    expect(submitAsyncRequest).toHaveBeenCalledTimes(1);
    expect(pollAsyncInference).not.toHaveBeenCalled();

    const handles = (first as { providerInvocations: never[] })
      .providerInvocations;
    objects.set(
      OUT,
      JSON.stringify({
        choices: [{ message: { content: "Paris." }, finish_reason: "stop" }],
        usage: { prompt_tokens: 14, completion_tokens: 3 },
        medialake: { computeSeconds: 0.38, bundleDigest: "a".repeat(64) },
      }),
    );
    pollAsyncInference.mockResolvedValueOnce({
      status: "succeeded",
      resultUri: "unused",
    });
    const done = await processRuntimeTextStep(payload(chat), step(handles, 1));
    expect(done.outcome).toBe("done");
    expect(submitAsyncRequest).toHaveBeenCalledTimes(1); // resumed, not resubmitted
    const answer = (
      done as { answer: Parameters<typeof textGenerationResponse>[1] }
    ).answer;
    expect(answer).toMatchObject({
      text: "Paris.",
      inputTokens: 14,
      outputTokens: 3,
      computeSeconds: 0.38,
      endpointName: "ml-dev-hf-qwen",
    });
    const response = textGenerationResponse(
      payload(chat),
      answer,
      { totalCost: 0.0005, currency: "USD" },
      1200,
    );
    expect(response).toMatchObject({
      output: { messages: [{ role: "assistant", content: "Paris." }] },
      usage: { inputTokens: 14, outputTokens: 3, computeSeconds: 0.38 },
      cost: { totalCost: 0.0005 },
      provider: { id: "internal", modelId: MODEL, deploymentId: DEPLOYMENT },
      diagnostics: {
        invocationId: "job-1",
        finishReason: "stop",
        latencyMs: 1200,
      },
    });
  });

  it("reports and prices the pool that served a pooled Deployment", async () => {
    servedByPool();
    current = view();
    const first = await processRuntimeTextStep(payload(chat), step());
    const handles = (first as { providerInvocations: never[] })
      .providerInvocations;
    objects.set(
      OUT,
      JSON.stringify({
        choices: [{ message: { content: "Paris." }, finish_reason: "stop" }],
        usage: { prompt_tokens: 14, completion_tokens: 3 },
        medialake: { computeSeconds: 0.38, bundleDigest: "a".repeat(64) },
      }),
    );
    pollAsyncInference.mockResolvedValueOnce({
      status: "succeeded",
      resultUri: "unused",
    });
    const done = await processRuntimeTextStep(payload(chat), step(handles, 1));
    const answer = (
      done as {
        answer: Parameters<typeof textGenerationResponse>[1] & {
          pricedInstance?: unknown;
        };
      }
    ).answer;
    expect(answer.instanceType).toBe("ml.p4de.24xlarge");
    expect(answer.pricedInstance).toMatchObject({
      instanceType: "ml.p4de.24xlarge",
    });
  });

  it("fails the job when the answer breaks the contract", async () => {
    const first = await processRuntimeTextStep(payload(chat), step());
    const handles = (first as { providerInvocations: never[] })
      .providerInvocations;
    objects.set(OUT, JSON.stringify({ choices: [] }));
    pollAsyncInference.mockResolvedValue({
      status: "succeeded",
      resultUri: "unused",
    });
    await expect(
      processRuntimeTextStep(payload(chat), step(handles, 1)),
    ).rejects.toThrow(/broke its contract/);
  });

  it("refuses a request without messages before submitting", async () => {
    await expect(
      processRuntimeTextStep(payload({ ...chat, input: {} }), step()),
    ).rejects.toBeInstanceOf(RuntimeTextRequestError);
    expect(submitAsyncRequest).not.toHaveBeenCalled();
  });

  it("refuses a model on another profile", async () => {
    current = view("tei-async");
    await expect(processRuntimeTextStep(payload(chat), step())).rejects.toThrow(
      /not served by the vllm-async profile/,
    );
    expect(submitAsyncRequest).not.toHaveBeenCalled();
  });
});

describe("a prompt-referenced vllm-async job (2026-11-19)", () => {
  const promptRef = {
    type: "prompt_service",
    promptRef: { promptId: "p_tags", version: 3 },
  };
  const compiled = (contract?: Record<string, unknown>) =>
    normalizeCompileResult({
      promptId: "p_tags",
      version: 3,
      ir: {
        messages: [
          { role: "system", parts: [{ type: "text", text: "You tag media." }] },
          {
            role: "user",
            parts: [{ type: "text", text: "Tag: a puppy on grass." }],
          },
        ],
        entityAnchors: [],
        estimatedTokens: 12,
      },
      ...(contract
        ? {
            outputContract: {
              schemaRef: null,
              jsonSchema: contract,
              enforcementMode: "post_hoc_validate",
              onUnsupported: "reject_destination",
              passCount: 1,
              segmentDefinitions: [],
            },
            resolvedOutputSchema: contract,
          }
        : {}),
    } as never);

  const model = {
    modelId: "internal/huggingface/Qwen/Qwen2.5-7B-Instruct#default",
    providerId: "internal",
    providerModelId: MODEL,
    region: "",
    status: "active",
    capabilities: ["chat"],
    inputModalities: ["text"],
    outputModalities: ["text"],
    transport: "internal-sagemaker",
  } as never;

  async function run(c: ReturnType<typeof compiled>, output: string) {
    _setRuntimeTextDeps({
      descriptors: () =>
        ({
          byProviderModelId: async (id: string) =>
            id === MODEL ? current : null,
        }) as unknown as RuntimeDescriptorClient,
      pinStore: () => new FakeStore(),
      routeContext: async () => undefined,
      s3: {
        send: vi.fn(async () => ({
          Body: {
            transformToByteArray: async () =>
              new TextEncoder().encode(objects.get(OUT)!),
          },
        })),
      } as never,
      compilePrompt: async () => c,
      resolveModel: async () => model,
    });
    const sent: unknown[] = [];
    submitAsyncRequest.mockImplementation(
      async (params: { body: (p: string) => unknown }) => {
        sent.push(params.body("ignored"));
        return {
          inferenceId: "inf-2",
          outputLocation: OUT,
          failureLocation: OUT,
          resultPrefix: "s3://b/x/",
          endpointName: "ml-dev-hf-qwen",
        };
      },
    );
    const req = {
      model: chat.model,
      mode: "chat",
      input: { maxTokens: 64 },
      prompt: promptRef,
    };
    const first = await processRuntimeTextStep(payload(req), step());
    objects.set(
      OUT,
      JSON.stringify({
        choices: [{ message: { content: output }, finish_reason: "stop" }],
        usage: { prompt_tokens: 30, completion_tokens: 8 },
        medialake: { computeSeconds: 0.5, bundleDigest: "a".repeat(64) },
      }),
    );
    pollAsyncInference.mockResolvedValueOnce({
      status: "succeeded",
      resultUri: "unused",
    });
    const done = await processRuntimeTextStep(
      payload(req),
      step((first as { providerInvocations: never[] }).providerInvocations, 1),
    );
    const answer = (
      done as { answer: Parameters<typeof textGenerationResponse>[1] }
    ).answer;
    return {
      sent,
      response: textGenerationResponse(payload(req), answer, null, 10),
    };
  }

  it("sends the compiled prompt's messages, not input.messages", async () => {
    const { sent, response } = await run(compiled(), "puppy, grass");
    expect(sent[0]).toMatchObject({
      messages: [
        { role: "system", content: "You tag media." },
        { role: "user", content: "Tag: a puppy on grass." },
      ],
      max_tokens: 64,
    });
    expect(response).toMatchObject({
      diagnostics: { promptId: "p_tags", promptVersion: 3 },
    });
  });

  it("instructs and validates an output contract, returning the object", async () => {
    const schema = {
      type: "object",
      properties: { tags: { type: "array", items: { type: "string" } } },
      required: ["tags"],
    };
    const ok = await run(compiled(schema), '{"tags": ["puppy", "grass"]}');
    const system = (
      ok.sent[0] as { messages: { role: string; content: string }[] }
    ).messages
      .filter((m) => m.role === "system")
      .map((m) => m.content)
      .join("\n");
    expect(system).toContain("JSON Schema");
    expect(ok.response).toMatchObject({
      output: { object: { tags: ["puppy", "grass"] } },
      diagnostics: { enforcementMode: "post_hoc_validate" },
    });
    expect(
      (ok.response.diagnostics as Record<string, unknown>).schemaViolations,
    ).toBeUndefined();

    const bad = await run(compiled(schema), '{"labels": []}');
    expect(
      (bad.response.diagnostics as Record<string, unknown>).schemaViolations,
    ).not.toHaveLength(0);
  });
});
