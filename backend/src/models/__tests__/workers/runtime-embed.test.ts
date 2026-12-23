/**
 * Self-hosted text embeddings (`internal` + `tei-async`): one TEI request per job on
 * the pinned Deployment, the output object read back and checked before the vectors are used.
 */

import { GetObjectCommand } from "@aws-sdk/client-s3";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type {
  JobRouting,
  RoutePinStore,
} from "../../application/pinned-route.js";
import type {
  RuntimeDescriptorClient,
  RuntimeModelView,
} from "../../infra/runtime-descriptors.js";
import type { HydratedJobPayload } from "../../infra/sqs-client.js";
import { fixtureView } from "../infra/runtime-fixture.js";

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

const { processEmbedding } =
  await import("../../workers/async-job-worker/embed-processor.js");
const {
  _setRuntimeEmbedDeps,
  _resetRuntimeEmbedDeps,
  RuntimeEmbedRequestError,
} = await import("../../workers/async-job-worker/runtime-embed.js");

const MODEL = "huggingface/BAAI/bge-small-en-v1.5#default";
const DEPLOYMENT = "01JC8ZK00000000000000000TE";
const OUT = "s3://b/runtime/hf-bge/async-output/assigned-1.out";

function view(dim = 4): RuntimeModelView {
  const base = fixtureView();
  const d = base.deployments[0]!;
  const descriptor = base.model.descriptor!;
  return {
    model: {
      ...base.model,
      providerModelId: MODEL,
      descriptor: {
        ...descriptor,
        capability: "embed",
        catalog: {
          ...descriptor.catalog,
          embedding: {
            input_name: "inputs",
            input_shape: [null],
            output_name: "embeddings",
            output_dim: dim,
          },
          source: {
            ...(descriptor.catalog.source ?? {}),
            profile: "tei-async",
          },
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
          endpointName: "ml-dev-hf-bge",
          io: {
            bucket: "b",
            inputPrefix: "runtime/hf-bge/async-input",
            outputPrefix: "runtime/hf-bge/async-output",
            failurePrefix: "runtime/hf-bge/async-failure",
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

function payload(items: unknown[]): HydratedJobPayload {
  return {
    jobId: "job-1",
    tenantId: "t-1",
    userId: "u-1",
    provider: "internal",
    providerModelId: MODEL,
    invocationType: "embedding",
    requestPayload: { items },
  } as unknown as HydratedJobPayload;
}

const text = (id: string, t: string) => ({
  id,
  modality: "text",
  content: { text: t },
});

beforeEach(() => {
  submitAsyncRequest.mockReset();
  pollAsyncInference.mockReset();
  objects = new Map();
  const store = new FakeStore();
  _setRuntimeEmbedDeps({
    descriptors: () =>
      ({
        byProviderModelId: async (id: string) => (id === MODEL ? view() : null),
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
        inputs: ["first", "second"],
        truncate: true,
      });
      return {
        inferenceId: "inf-1",
        outputLocation: OUT,
        failureLocation: "s3://b/runtime/hf-bge/async-failure/assigned-1.out",
        resultPrefix: "s3://b/x/",
        endpointName: "ml-dev-hf-bge",
      };
    },
  );
});

afterEach(() => _resetRuntimeEmbedDeps());

describe("a tei-async embedding job", () => {
  it("submits one TEI request, then returns one checked vector per item", async () => {
    const items = [text("a", "first"), text("b", "second")];
    // The first pickup submits and parks: a CPU endpoint scaled to zero takes minutes.
    const first = await processEmbedding(payload(items), [], 0, 600_000);
    expect(first.outcome).toBe("pending");
    expect(submitAsyncRequest).toHaveBeenCalledTimes(1);
    expect(pollAsyncInference).not.toHaveBeenCalled();

    const handles = (first as unknown as { providerInvocations: never[] })
      .providerInvocations;
    objects.set(
      OUT,
      JSON.stringify([
        [0.1, 0.2, 0.3, 0.4],
        [0.5, 0.6, 0.7, 0.8],
      ]),
    );
    pollAsyncInference.mockResolvedValueOnce({
      status: "succeeded",
      resultUri: "unused",
    });
    const done = await processEmbedding(payload(items), handles, 1, 600_000);
    expect(done.outcome).toBe("completed");
    const result = (
      done as unknown as {
        result: {
          embeddings: { id: string; vector: number[] }[];
          dimension: number;
        };
      }
    ).result;
    expect(result.embeddings.map((e) => e.id)).toEqual(["a", "b"]);
    expect(result.embeddings[1]!.vector).toEqual([0.5, 0.6, 0.7, 0.8]);
    expect(submitAsyncRequest).toHaveBeenCalledTimes(1); // resumed, not resubmitted
  });

  it("prices a 1.1.0 envelope on compute seconds instead of tokens", async () => {
    const items = [text("a", "first"), text("b", "second")];
    const first = await processEmbedding(payload(items), [], 0, 600_000);
    const handles = (first as unknown as { providerInvocations: never[] })
      .providerInvocations;
    objects.set(
      OUT,
      JSON.stringify({
        embeddings: [
          [0.1, 0.2, 0.3, 0.4],
          [0.5, 0.6, 0.7, 0.8],
        ],
        medialake: { computeSeconds: 0.042 },
      }),
    );
    pollAsyncInference.mockResolvedValueOnce({
      status: "succeeded",
      resultUri: "unused",
    });
    const done = (await processEmbedding(
      payload(items),
      handles,
      1,
      600_000,
    )) as unknown as {
      outcome: string;
      usage: Record<string, number>;
      expected: string[];
      incomplete: string[];
    };
    expect(done.outcome).toBe("completed");
    expect(done.usage.computeSeconds).toBe(0.042);
    expect(done.expected).toContain("computeSeconds");
    expect(done.expected).not.toContain("inputTokens");
    expect(done.incomplete).not.toContain("inputTokens");
  });

  it("fails the job when the output breaks the contract", async () => {
    const items = [text("a", "first"), text("b", "second")];
    const first = await processEmbedding(payload(items), [], 0, 600_000);
    const handles = (first as unknown as { providerInvocations: never[] })
      .providerInvocations;
    objects.set(OUT, JSON.stringify([[0.1, 0.2, 0.3]]));
    pollAsyncInference.mockResolvedValue({
      status: "succeeded",
      resultUri: "unused",
    });
    await expect(
      processEmbedding(payload(items), handles, 1, 600_000),
    ).rejects.toThrow(/broke its contract/);
  });

  it("refuses a non-text item before anything is submitted", async () => {
    const image = {
      id: "i",
      modality: "image",
      content: { s3Uri: "s3://b/k" },
    };
    await expect(
      processEmbedding(payload([image]), [], 0, 600_000),
    ).rejects.toBeInstanceOf(RuntimeEmbedRequestError);
    expect(submitAsyncRequest).not.toHaveBeenCalled();
  });
});
