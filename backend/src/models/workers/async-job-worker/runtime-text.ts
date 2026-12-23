/**
 * Chat on a self-hosted `vllm-async` model.
 *
 * One job is one chat request: the stored `/invoke` request's `input.messages`, bounded by the
 * package's chat contract, submitted to the Deployment the route chooser pins (home or a
 * location), polled on SageMaker's output and failure paths, and read back from the output
 * object, which IS `vllm-serving`'s response. Outside home both the poll and the read go through
 * the location's gateway.
 *
 * The answer is model output: {@link parseVllmResult} checks it before anything is stored. The
 * job is priced on the engine's compute seconds at the instance's hourly rate.
 */

import { Logger } from "@aws-lambda-powertools/logger";
import { GetObjectCommand, S3Client } from "@aws-sdk/client-s3";
import type { ModelMessage } from "ai";
import type { InvokeRequest, Message } from "../../api/models.js";
import { resolveModelReference } from "../../domain/catalog-resolver.js";
import { applyGates } from "../../domain/destination-profile.js";
import {
  resolveIrMedia,
  translateIrToCoreMessages,
} from "../../domain/ir-translator.js";
import type { CompileResult } from "../../domain/prompt-ir.js";
import type { ResolvedModel } from "../../domain/models.js";
import {
  extractJson,
  validateAgainstSchema,
  type SchemaViolation,
} from "../../domain/schema-validator.js";
import { buildSchemaInstruction } from "../../infra/contract-executor.js";
import { resolvePrompt } from "../../infra/prompt-resolver.js";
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
  VLLM_ASYNC_PROFILE,
  VLLM_DEFAULT_MAX_OUTPUT_TOKENS,
  VLLM_MAX_OUTPUT_BYTES,
  VllmContractError,
  buildVllmRequest,
  parseVllmResult,
  type VllmRequest,
  type VllmResult,
} from "../../infra/profiles/vllm-async.js";
import { routeContextFor } from "../../infra/route-context.js";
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

const logger = new Logger({ serviceName: "models-runtime-text" });

/** Re-driven every 30 s for at most an hour: a cold GPU loads a 15 GB model in minutes. */
const REQUEUE_DELAY_SECONDS = 30;
const MAX_PICKUPS = 120;

export class RuntimeTextFailedError extends Error {
  readonly code = "TEXT_GENERATION_FAILED";
  readonly statusCode: number;
  constructor(message: string, statusCode = 502) {
    super(message);
    this.name = "RuntimeTextFailedError";
    this.statusCode = statusCode;
  }
}

/** The request's own fault (no messages, a media part, too long): 422 and never retried. */
export class RuntimeTextRequestError extends Error {
  readonly code = "VALIDATION_ERROR";
  readonly statusCode = 422;
  constructor(message: string) {
    super(message);
    this.name = "RuntimeTextRequestError";
  }
}

// ─── Dependencies (test seam) ────────────────────────────────────────────

export interface RuntimeTextDeps {
  descriptors: () => RuntimeDescriptorClient | null;
  chooser: RouteChooser;
  pinStore: (
    payload: Pick<HydratedJobPayload, "tenantId" | "jobId">,
  ) => RoutePinStore;
  routeContext: (
    payload: Pick<HydratedJobPayload, "tenantId">,
  ) => Promise<RoutePolicyContext | undefined>;
  s3: Pick<S3Client, "send">;
  /** Compile a Prompt Service reference (its version was pinned at submission). */
  compilePrompt: (
    prompt: NonNullable<InvokeRequest["prompt"]>,
    tenantId: string,
  ) => Promise<CompileResult>;
  /** The catalog's view of this model, for the prompt's capability gates. */
  resolveModel: (payload: HydratedJobPayload) => Promise<ResolvedModel>;
}

const DEFAULT_DEPS: RuntimeTextDeps = {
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
  compilePrompt: (prompt, tenantId) => resolvePrompt(prompt as never, tenantId),
  resolveModel: (payload) =>
    resolveModelReference(
      {
        kind: "providerModel",
        providerId: payload.provider,
        providerModelId: payload.providerModelId,
      } as never,
      {
        tenantId: payload.tenantId,
        userId: payload.userId,
        correlationId: payload.jobId,
      },
    ),
};

let deps: RuntimeTextDeps = DEFAULT_DEPS;

export function _setRuntimeTextDeps(overrides: Partial<RuntimeTextDeps>): void {
  deps = { ...DEFAULT_DEPS, ...overrides };
}

export function _resetRuntimeTextDeps(): void {
  deps = DEFAULT_DEPS;
}

// ─── Helpers ─────────────────────────────────────────────────────────────

async function modelView(
  payload: HydratedJobPayload,
): Promise<RuntimeModelView> {
  const client = deps.descriptors();
  if (!client) {
    throw new SageMakerNotConfiguredError(
      `${RUNTIME_TABLE_ENV} is unset, so the runtime text path cannot read the model's ` +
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
  if (view.model.descriptor?.catalog.source?.profile !== VLLM_ASYNC_PROFILE) {
    throw new RuntimeTextFailedError(
      `Runtime model '${payload.providerModelId}' is not served by the ${VLLM_ASYNC_PROFILE} profile`,
      422,
    );
  }
  return view;
}

/** The package's answer bound (its reviewed chat contract). */
function maxOutputTokensOf(view: RuntimeModelView): number {
  const value = view.model.descriptor?.catalog.text?.max_output_tokens;
  return typeof value === "number" && Number.isInteger(value) && value > 0
    ? value
    : VLLM_DEFAULT_MAX_OUTPUT_TOKENS;
}

function storedRequest(payload: HydratedJobPayload): InvokeRequest {
  const stored = (payload.requestPayload ?? {}) as { request?: InvokeRequest };
  if (!stored.request) {
    throw new RuntimeTextFailedError(
      `Job '${payload.jobId}' has no stored invoke request; cannot execute`,
      500,
    );
  }
  return stored.request;
}

/** A compiled prompt, what it enforces, and the messages it sends. */
interface PromptPlan {
  compiled: CompileResult;
  messages: Message[];
  schema: Record<string, unknown> | null;
  /** `prompt_instructed` or `post_hoc_validate`: the only modes a plain chat engine can do. */
  enforcement: string | null;
  validate: boolean;
}

/** IR translation output as plain chat turns: vLLM here takes text only. */
export function toTextMessages(messages: readonly ModelMessage[]): Message[] {
  return messages.map((m, i) => {
    if (m.role !== "system" && m.role !== "user" && m.role !== "assistant") {
      throw new RuntimeTextRequestError(
        `the prompt's message ${i} has role '${m.role}', which a self-hosted chat model cannot take`,
      );
    }
    if (typeof m.content === "string")
      return { role: m.role, content: m.content };
    const text = (m.content as { type: string; text?: string }[])
      .map((part) => {
        if (part.type !== "text") {
          throw new RuntimeTextRequestError(
            `the prompt's message ${i} holds a ${part.type} part; the ${VLLM_ASYNC_PROFILE} profile is text only`,
          );
        }
        return part.text ?? "";
      })
      .join("\n");
    return { role: m.role, content: text };
  });
}

async function planPrompt(
  payload: HydratedJobPayload,
  prompt: NonNullable<InvokeRequest["prompt"]>,
): Promise<PromptPlan> {
  const compiled = await deps.compilePrompt(prompt, payload.tenantId);
  const gates = applyGates(
    compiled,
    await deps.resolveModel(payload),
    undefined,
  );
  const schema = compiled.output?.resolvedSchema ?? null;
  const mode = gates.enforcement?.mode ?? null;
  if (
    mode &&
    schema &&
    mode !== "prompt_instructed" &&
    mode !== "post_hoc_validate"
  ) {
    throw new RuntimeTextRequestError(
      `the prompt's output contract needs '${mode}', which a self-hosted chat model cannot ` +
        "enforce; use prompt_instructed or post_hoc_validate",
    );
  }
  // A self-hosted text model takes no media, so nothing resolves: a media part is
  // refused below by `toTextMessages`.
  const resolved = await resolveIrMedia(compiled.ir, async () => null);
  const messages = translateIrToCoreMessages(resolved, gates.profile, {
    ...(mode && schema
      ? { appendSystemInstruction: buildSchemaInstruction(schema) }
      : {}),
    useCacheBoundaries: false,
  });
  return {
    compiled,
    messages: toTextMessages(messages),
    schema,
    enforcement: mode,
    validate: Boolean(
      schema &&
      (mode === "post_hoc_validate" || gates.enforcement?.retryOnViolation),
    ),
  };
}

/** The contracted object and any violations, as the chat `/invoke` path reports them. */
function checkContract(
  text: string,
  plan: PromptPlan,
): { object: unknown; violations: SchemaViolation[] } {
  if (!plan.schema) return { object: null, violations: [] };
  let object: unknown = null;
  try {
    object = extractJson(text);
  } catch {
    return plan.validate
      ? {
          object: null,
          violations: [{ path: "", message: "the answer is not JSON" }],
        }
      : { object: null, violations: [] };
  }
  if (!plan.validate) return { object, violations: [] };
  return {
    object,
    violations: validateAgainstSchema(object, plan.schema as never).violations,
  };
}

async function pinnedTarget(
  payload: HydratedJobPayload,
  handle: ProviderInvocationHandle,
): Promise<TargetDescriptor> {
  const routing = handle.routing;
  if (!routing) {
    throw new RuntimeTextFailedError(
      `Inference '${handle.invocationArn}' carries no pinned Deployment; it cannot be resumed.`,
    );
  }
  const target = (await modelView(payload)).deployments.find(
    (d) => d.deploymentId === routing.deploymentId,
  )?.targetDescriptor;
  if (!target) {
    throw new RuntimeTextFailedError(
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
  if (!match) throw new RuntimeTextFailedError(`'${uri}' is not an s3:// URI`);
  return { bucket: match[1]!, key: match[2]! };
}

/** The output object: vllm-serving's response body (through the gateway outside home). */
async function readOutput(
  outputUri: string,
  entry: SageMakerEndpointEntry,
): Promise<unknown> {
  const { bucket, key } = parseS3Uri(outputUri);
  let raw: Buffer;
  if (entry.gateway) {
    raw = Buffer.from(
      await readTargetObject(entry, bucket, key, VLLM_MAX_OUTPUT_BYTES),
    );
  } else {
    const response = await deps.s3.send(
      new GetObjectCommand({ Bucket: bucket, Key: key }),
    );
    raw = Buffer.from(
      (await response.Body?.transformToByteArray()) ?? new Uint8Array(),
    );
  }
  if (raw.length > VLLM_MAX_OUTPUT_BYTES) {
    throw new RuntimeTextFailedError(
      `${outputUri} exceeds ${VLLM_MAX_OUTPUT_BYTES} bytes`,
    );
  }
  try {
    return JSON.parse(raw.toString("utf-8"));
  } catch {
    throw new RuntimeTextFailedError(`${outputUri} is not JSON`);
  }
}

// ─── The task ────────────────────────────────────────────────────────────

/** What a prompt-referenced job adds: the prompt it ran and its output contract's result. */
export interface RuntimeTextPromptResult {
  promptId: string;
  promptVersion: string;
  enforcementMode?: string;
  object?: unknown;
  violations: SchemaViolation[];
}

export interface RuntimeTextAnswer extends VllmResult {
  prompt?: RuntimeTextPromptResult;
  routing: HandleRouting;
  endpointName: string;
  inferenceId: string;
  instanceType?: string;
  /** Set when a pool of instance types served the job: the type to price at. */
  pricedInstance?: PricedInstance;
  region?: string;
}

function task(
  payload: HydratedJobPayload,
  request: InvokeRequest,
): ProviderTaskAdapter<RuntimeTextAnswer, RuntimeTextAnswer> {
  let endpoint = "(not routed)";
  return {
    name: "sagemaker-async-text",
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
      const plan = request.prompt
        ? await planPrompt(payload, request.prompt)
        : null;
      let body: VllmRequest;
      try {
        body = buildVllmRequest(
          plan ? plan.messages : request.input?.messages,
          {
            ...(request.input?.maxTokens !== undefined
              ? { maxTokens: request.input.maxTokens }
              : {}),
            ...(request.input?.temperature !== undefined
              ? { temperature: request.input.temperature }
              : {}),
          },
          maxOutputTokensOf(view),
        );
      } catch (error) {
        if (error instanceof VllmContractError)
          throw new RuntimeTextRequestError(error.message);
        throw error;
      }
      const result = await submitPinned({
        chooser: deps.chooser,
        view,
        idempotencyKey: payload.jobId,
        store: deps.pinStore(payload),
        submit: async (decision) => {
          const submission = await submitAsyncRequest({
            target: decision.target,
            jobId: payload.jobId,
            logFields: {
              profile: VLLM_ASYNC_PROFILE,
              messages: body.messages.length,
            },
            body: () => body,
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
      let answer: VllmResult & { prompt?: RuntimeTextPromptResult };
      try {
        answer = parseVllmResult(await readOutput(where.outputLocation, entry));
      } catch (error) {
        if (error instanceof VllmContractError) {
          throw new RuntimeTextFailedError(
            `The ${VLLM_ASYNC_PROFILE} response broke its contract: ${error.message}`,
          );
        }
        throw error;
      }
      if (request.prompt) {
        const plan = await planPrompt(payload, request.prompt);
        const contract = checkContract(answer.text, plan);
        answer = {
          ...answer,
          prompt: {
            promptId: plan.compiled.promptId,
            promptVersion: plan.compiled.version ?? "draft",
            ...(plan.enforcement ? { enforcementMode: plan.enforcement } : {}),
            ...(contract.object !== null ? { object: contract.object } : {}),
            violations: contract.violations,
          },
        };
      }
      const serving = await resolveServingInstance(entry);
      logger.info("Runtime text generation completed", {
        jobId: payload.jobId,
        endpointName: entry.endpointName,
        outputTokens: answer.outputTokens,
        computeSeconds: answer.computeSeconds,
      });
      return {
        state: "done",
        result: {
          ...answer,
          routing: handle.routing!,
          endpointName: entry.endpointName,
          inferenceId: handle.invocationArn,
          ...(serving.instanceType ? { instanceType: serving.instanceType } : {}),
          ...(serving.priced ? { pricedInstance: serving.priced } : {}),
          ...(entry.billing.region ? { region: entry.billing.region } : {}),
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
      new RuntimeTextFailedError(
        `Text generation failed on '${endpoint}': ${first!.reason}`,
      ),
    timeout: () =>
      new RuntimeTextFailedError(
        `Text generation did not complete within ${MAX_PICKUPS} polls on '${endpoint}'.`,
      ),
  };
}

export type RuntimeTextStep =
  | {
      outcome: "pending";
      providerInvocations: ProviderInvocationHandle[];
      requeueDelaySeconds: number;
    }
  | {
      outcome: "done";
      answer: RuntimeTextAnswer;
      providerInvocations: ProviderInvocationHandle[];
    };

/** One pickup of a `text_generation` job. */
export async function processRuntimeTextStep(
  payload: HydratedJobPayload,
  step: TaskStepContext,
): Promise<RuntimeTextStep> {
  const request = storedRequest(payload);
  const outcome = await runProviderTask(task(payload, request), payload, step);
  if (outcome.state === "pending") {
    return {
      outcome: "pending",
      providerInvocations: outcome.providerInvocations,
      requeueDelaySeconds: outcome.requeueDelaySeconds,
    };
  }
  return {
    outcome: "done",
    answer: outcome.output,
    providerInvocations: outcome.providerInvocations.map((h) => ({
      ...h,
      status: "Completed" as const,
    })),
  };
}

/**
 * The job result in the shape a chat `/invoke` returns (`execute-invocation.ts`), so a caller
 * reads `output.messages` the same way whichever model answered.
 */
export function textGenerationResponse(
  payload: HydratedJobPayload,
  answer: RuntimeTextAnswer,
  cost: { totalCost: number | null; currency: string } | null,
  latencyMs: number | undefined,
): Record<string, unknown> {
  return {
    output: {
      messages: answer.text
        ? [{ role: "assistant", content: answer.text }]
        : [],
      toolCalls: [],
      // The contracted object, beside the text, as the chat `/invoke` path returns it.
      ...(answer.prompt?.object !== undefined
        ? { object: answer.prompt.object }
        : {}),
    },
    usage: {
      inputTokens: answer.inputTokens,
      outputTokens: answer.outputTokens,
      computeSeconds: answer.computeSeconds,
    },
    cost,
    provider: {
      id: payload.provider,
      modelId: payload.providerModelId,
      region: answer.region ?? payload.region ?? "",
      profile: VLLM_ASYNC_PROFILE,
      endpointName: answer.endpointName,
      inferenceId: answer.inferenceId,
      deploymentId: answer.routing.deploymentId,
      locationId: answer.routing.locationId,
      ...(answer.instanceType ? { instanceType: answer.instanceType } : {}),
    },
    diagnostics: {
      invocationId: payload.jobId,
      resolvedModelId: payload.logicalModelId,
      aliasId: payload.aliasId ?? null,
      routeIndex: payload.routeIndex ?? null,
      ...(latencyMs !== undefined ? { latencyMs } : {}),
      retryCount: 0,
      finishReason: answer.finishReason,
      ...(answer.prompt
        ? {
            promptId: answer.prompt.promptId,
            promptVersion: answer.prompt.promptVersion,
            ...(answer.prompt.enforcementMode
              ? { enforcementMode: answer.prompt.enforcementMode }
              : {}),
            ...(answer.prompt.violations.length
              ? { schemaViolations: answer.prompt.violations }
              : {}),
          }
        : {}),
    },
  };
}
