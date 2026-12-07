/**
 * The `tei-async` contract adapter.
 *
 * Text Embeddings Inference behind SageMaker async (`tei-cpu-serving`). The request body is
 * TEI's own and so is the response: SageMaker writes the response body to the output path, so
 * there is no result file. Recorded from a real run:
 *
 *   request   {"inputs": ["<text>", ...], "truncate": true}   application/json
 *   response  [[<float>, ...], ...]                           one array per input, in order
 *             tei-cpu-serving 1.1.0 wraps it with the engine's time for the request:
 *             {"embeddings": [[...], ...], "medialake": {"computeSeconds": <float>}}
 *   failure   plain text in the failure path, for example "missing field `inputs`"
 *
 * The response is model output, so it is checked before use: one vector per input, every one
 * the width the package's reviewed embedding contract names, every value a finite number.
 */

import type { EmbedItem } from "../../domain/models.js";

export const TEI_ASYNC_PROFILE = "tei-async";

/** TEI's default `--max-client-batch-size`: one job is one request, so a job holds at most this. */
export const TEI_MAX_ITEMS = 32;
/** Per text; TEI truncates tokens past the model's limit, this only bounds the request. */
export const TEI_MAX_TEXT_CHARS = 32_000;
/** Bounded so the output stays far under the location gateway's 4.5 MB fetch. */
export const TEI_MAX_DIMENSION = 4096;

export class TeiContractError extends Error {
  readonly code = "TEI_CONTRACT";
  constructor(message: string) {
    super(message);
    this.name = "TeiContractError";
  }
}

export interface TeiRequest {
  inputs: string[];
  truncate: true;
}

/** The texts of a job's items, in item order; only text items are servable. */
export function teiTexts(items: readonly EmbedItem[]): string[] {
  if (items.length === 0)
    throw new TeiContractError("an embedding job needs at least one item");
  if (items.length > TEI_MAX_ITEMS) {
    throw new TeiContractError(
      `the ${TEI_ASYNC_PROFILE} profile embeds at most ${TEI_MAX_ITEMS} items per job, not ${items.length}`,
    );
  }
  return items.map((item) => {
    if (item.modality !== "text") {
      throw new TeiContractError(
        `item '${item.id}' is ${item.modality}; the ${TEI_ASYNC_PROFILE} profile embeds text only`,
      );
    }
    const text = item.content?.text;
    if (typeof text !== "string" || text.length === 0) {
      throw new TeiContractError(`item '${item.id}' has no content.text`);
    }
    if (text.length > TEI_MAX_TEXT_CHARS) {
      throw new TeiContractError(
        `item '${item.id}' is ${text.length} characters (limit ${TEI_MAX_TEXT_CHARS})`,
      );
    }
    return text;
  });
}

export function buildTeiRequest(items: readonly EmbedItem[]): TeiRequest {
  return { inputs: teiTexts(items), truncate: true };
}

/** The vectors in the response, checked against the item count and the reviewed width. */
export function parseTeiResult(
  raw: unknown,
  count: number,
  dimension: number,
): number[][] {
  if (
    !Number.isInteger(dimension) ||
    dimension <= 0 ||
    dimension > TEI_MAX_DIMENSION
  ) {
    throw new TeiContractError(
      `the package's embedding width ${dimension} is not usable`,
    );
  }
  if (!Array.isArray(raw))
    throw new TeiContractError("the response is not a JSON array");
  if (raw.length !== count) {
    throw new TeiContractError(
      `the response has ${raw.length} vectors for ${count} inputs`,
    );
  }
  return raw.map((vector, index) => {
    if (!Array.isArray(vector) || vector.length !== dimension) {
      throw new TeiContractError(
        `vector ${index} has ${Array.isArray(vector) ? vector.length : "no"} values, not ${dimension}`,
      );
    }
    if (!vector.every((v) => typeof v === "number" && Number.isFinite(v))) {
      throw new TeiContractError(
        `vector ${index} holds a value that is not a finite number`,
      );
    }
    return vector as number[];
  });
}

/** The vectors and, from tei-cpu-serving 1.1.0, the engine's time for the request. */
export interface TeiParsed {
  vectors: number[][];
  computeSeconds?: number;
}

/**
 * Either response shape: TEI's bare array (1.0.0 images) or the 1.1.0 envelope. The
 * envelope's compute time is what the job is priced on; a bare array leaves it unpriced.
 */
export function parseTeiResponse(
  raw: unknown,
  count: number,
  dimension: number,
): TeiParsed {
  if (Array.isArray(raw))
    return { vectors: parseTeiResult(raw, count, dimension) };
  if (!raw || typeof raw !== "object") {
    throw new TeiContractError(
      "the response is neither a JSON array nor an object",
    );
  }
  const doc = raw as {
    embeddings?: unknown;
    medialake?: { computeSeconds?: unknown };
  };
  const vectors = parseTeiResult(doc.embeddings, count, dimension);
  const seconds = doc.medialake?.computeSeconds;
  if (seconds === undefined) return { vectors };
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) {
    throw new TeiContractError(
      "medialake.computeSeconds is not a finite non-negative number",
    );
  }
  return { vectors, computeSeconds: seconds };
}
