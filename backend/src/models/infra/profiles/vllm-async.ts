/**
 * The `vllm-async` contract adapter.
 *
 * vLLM behind SageMaker async (`vllm-serving` 1.0.0). The image's proxy takes one chat request
 * with only the reviewed fields and writes vLLM's chat completion, plus a `medialake` block, to
 * the output path:
 *
 *   request   {"messages": [{"role", "content"}...], "max_tokens", "temperature"?}
 *             (the proxy also accepts top_p, stop and seed; the invoke input has no such fields)
 *   response  {"choices": [{"message": {"content"}, "finish_reason"}],
 *              "usage": {"prompt_tokens", "completion_tokens"},
 *              "medialake": {"computeSeconds", "bundleDigest"}}
 *   refusal   {"error": {"code", "message"}} with a 400 (SageMaker writes it to the failure path)
 *
 * The response is model output, so it is checked before use: one choice with text content,
 * non-negative integer token counts and a finite compute time.
 */

import type { Message } from "../../api/models.js";

export const VLLM_ASYNC_PROFILE = "vllm-async";

/** One request's prompt text, summed over every message; the context bound is the engine's. */
export const VLLM_MAX_PROMPT_CHARS = 400_000;
/** Bounded so the output stays far under the location gateway's 4.5 MB fetch. */
export const VLLM_MAX_OUTPUT_BYTES = 2 * 1024 * 1024;
/** The answer bound when the package declares none (the vllm-async package's own). */
export const VLLM_DEFAULT_MAX_OUTPUT_TOKENS = 4096;

export class VllmContractError extends Error {
  readonly code = "VLLM_CONTRACT";
  constructor(message: string) {
    super(message);
    this.name = "VllmContractError";
  }
}

export interface VllmRequest {
  messages: { role: "system" | "user" | "assistant"; content: string }[];
  max_tokens: number;
  temperature?: number;
}

export interface VllmOptions {
  maxTokens?: number;
  temperature?: number;
}

/** A message's text: a string, or text parts joined. Media parts have no engine here. */
function textOf(message: Message, index: number): string {
  if (typeof message.content === "string") return message.content;
  return message.content
    .map((part) => {
      if (part.type !== "text") {
        throw new VllmContractError(
          `messages[${index}] holds a ${part.type} part; the ${VLLM_ASYNC_PROFILE} profile is text only`,
        );
      }
      return part.text;
    })
    .join("\n");
}

export function buildVllmRequest(
  messages: readonly Message[] | undefined,
  options: VllmOptions,
  maxOutputTokens: number = VLLM_DEFAULT_MAX_OUTPUT_TOKENS,
): VllmRequest {
  if (!messages || messages.length === 0) {
    throw new VllmContractError(
      "a text-generation job needs input.messages (a prompt reference is not supported yet)",
    );
  }
  const clean = messages.map((m, i) => ({
    role: m.role,
    content: textOf(m, i),
  }));
  const chars = clean.reduce((n, m) => n + m.content.length, 0);
  if (chars > VLLM_MAX_PROMPT_CHARS) {
    throw new VllmContractError(
      `the messages hold ${chars} characters (limit ${VLLM_MAX_PROMPT_CHARS})`,
    );
  }
  const request: VllmRequest = {
    messages: clean,
    max_tokens: Math.max(
      1,
      Math.min(options.maxTokens ?? 1024, maxOutputTokens),
    ),
  };
  if (options.temperature !== undefined)
    request.temperature = options.temperature;
  return request;
}

export interface VllmResult {
  text: string;
  finishReason: string;
  inputTokens: number;
  outputTokens: number;
  computeSeconds: number;
}

function count(value: unknown, name: string): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) {
    throw new VllmContractError(`usage.${name} is not a non-negative integer`);
  }
  return value;
}

/** The answer in the response, checked against the contract above. */
export function parseVllmResult(raw: unknown): VllmResult {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    throw new VllmContractError("the response is not a JSON object");
  }
  const doc = raw as Record<string, unknown>;
  if (doc.error !== undefined) {
    const message = (doc.error as { message?: unknown })?.message;
    throw new VllmContractError(
      `the engine answered an error: ${typeof message === "string" ? message : "unknown"}`,
    );
  }
  const choices = doc.choices;
  if (!Array.isArray(choices) || choices.length !== 1) {
    throw new VllmContractError(
      "the response does not hold exactly one choice",
    );
  }
  const choice = choices[0] as {
    message?: { content?: unknown };
    finish_reason?: unknown;
  };
  const text = choice?.message?.content;
  if (typeof text !== "string") {
    throw new VllmContractError("the choice has no text content");
  }
  const usage = (doc.usage ?? {}) as Record<string, unknown>;
  const seconds = (doc.medialake as { computeSeconds?: unknown } | undefined)
    ?.computeSeconds;
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) {
    throw new VllmContractError(
      "medialake.computeSeconds is not a finite non-negative number",
    );
  }
  return {
    text,
    finishReason:
      typeof choice.finish_reason === "string"
        ? choice.finish_reason
        : "unknown",
    inputTokens: count(usage.prompt_tokens, "prompt_tokens"),
    outputTokens: count(usage.completion_tokens, "completion_tokens"),
    computeSeconds: seconds,
  };
}
