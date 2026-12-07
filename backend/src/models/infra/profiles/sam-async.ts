/**
 * The `sam-async` profile's contract adapter: Segment Anything (SAM 2 and SAM 3) image
 * segmentation.
 *
 * Pure: it turns the Models Service's segmentation request into the `sam-serving`
 * container's `image.segment-request.v1`, and checks the container's `result.json`
 * (`image.segment-result.v1`) before anything reads the masks it names. Transport, routing and
 * storage are the caller's (`workers/async-job-worker/runtime-segment.ts`).
 *
 * The container's output is model output, so it is checked as untrusted: every mask URI must be
 * an object under this job's own result prefix in the Deployment's bucket, and every count,
 * box and size must be in range. A result naming any other object is refused rather than read.
 */

/** The request schema `sam-serving` accepts. */
export const SEGMENT_REQUEST_SCHEMA = "image.segment-request.v1";
/** The `result.json` schema it writes. */
export const SEGMENT_RESULT_SCHEMA = "image.segment-result.v1";
/** The profile this adapter belongs to. */
export const SAM_ASYNC_PROFILE = "sam-async";

/** Limits shared with the container (`src/serve.py`); its test pins them. */
export const SEGMENT_LIMITS = {
  maxPromptChars: 200,
  maxBoxes: 16,
  maxPoints: 32,
  maxInstances: 100,
  defaultMaxInstances: 50,
} as const;

/** Maximum size of one mask PNG the worker will copy (a 1-bit 4096² PNG is about 2 MB). */
export const MAX_MASK_BYTES = 8 * 1024 * 1024;

export class SegmentContractError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SegmentContractError";
  }
}

/** A prompt box in source-image pixels; `negative` excludes a region. */
export interface SegmentBox {
  x: number;
  y: number;
  width: number;
  height: number;
  label?: "positive" | "negative";
}

/** A prompt point in source-image pixels; `negative` marks a pixel outside the object. */
export interface SegmentPoint {
  x: number;
  y: number;
  label?: "positive" | "negative";
}

/** The prompt kinds a model declares (`segmentation.prompts`); `auto` is no prompt at all. */
export type SegmentPromptKind = "text" | "box" | "point" | "auto";

/** The segmentation request as the Models Service stores it (`/segment` jobs). */
export interface StoredSegmentRequest {
  text?: string;
  boxes?: SegmentBox[];
  points?: SegmentPoint[];
  options?: {
    threshold?: number;
    maskThreshold?: number;
    maxInstances?: number;
  };
}

export interface SegmentRequest {
  schema: typeof SEGMENT_REQUEST_SCHEMA;
  tenantId: string;
  jobId: string;
  input: {
    imageUri: string;
    text?: string;
    boxes?: SegmentBox[];
    points?: SegmentPoint[];
  };
  options: {
    threshold?: number;
    maskThreshold?: number;
    maxInstances?: number;
  };
  output: { resultPrefix: string };
}

function numberIn(
  value: unknown,
  name: string,
  low: number,
  high: number,
): number {
  if (
    typeof value !== "number" ||
    !Number.isFinite(value) ||
    value < low ||
    value > high
  ) {
    throw new SegmentContractError(
      `${name} must be a number in [${low}, ${high}]`,
    );
  }
  return value;
}

function integerIn(
  value: unknown,
  name: string,
  low: number,
  high: number,
): number {
  if (
    typeof value !== "number" ||
    !Number.isInteger(value) ||
    value < low ||
    value > high
  ) {
    throw new SegmentContractError(
      `${name} must be an integer in [${low}, ${high}]`,
    );
  }
  return value;
}

/**
 * Refuse a prompt the model cannot take, from the prompt kinds it declares. SAM 2 declares
 * `box`, `point` and `auto`: positive boxes (one object each), points that mark one object or
 * refine a single box, or nothing (every object). SAM 3 declares `text` and `box`: a concept as
 * a phrase, boxes (negative ones exclude), or both. The container applies the same rules.
 */
export function checkSegmentPrompt(
  request: StoredSegmentRequest,
  prompts: readonly SegmentPromptKind[],
): void {
  const boxes = request.boxes ?? [];
  const points = request.points ?? [];
  const has = (kind: SegmentPromptKind) => prompts.includes(kind);
  if (request.text !== undefined && !has("text")) {
    throw new SegmentContractError(
      `this model takes no text prompt; it takes ${prompts.join(", ")}`,
    );
  }
  if (points.length && !has("point")) {
    throw new SegmentContractError(
      `this model takes no points; it takes ${prompts.join(", ")}`,
    );
  }
  if (boxes.length && !has("box")) {
    throw new SegmentContractError(
      `this model takes no boxes; it takes ${prompts.join(", ")}`,
    );
  }
  const positiveBox = boxes.some((b) => (b.label ?? "positive") === "positive");
  if (has("text")) {
    // A concept model: a phrase, a positive box, or both.
    if (!request.text && !positiveBox) {
      throw new SegmentContractError("give text, a positive box, or both");
    }
    return;
  }
  if (boxes.some((b) => b.label === "negative")) {
    throw new SegmentContractError(
      "this model takes positive boxes only: each box is one object",
    );
  }
  if (points.length && boxes.length > 1) {
    throw new SegmentContractError("points refine at most one box");
  }
  if (
    points.length &&
    !points.some((p) => (p.label ?? "positive") === "positive")
  ) {
    throw new SegmentContractError("give at least one positive point");
  }
  if (!boxes.length && !points.length && !has("auto")) {
    throw new SegmentContractError(
      `give a prompt: this model takes ${prompts.join(", ")}`,
    );
  }
}

/**
 * Build the container request. Every field is validated here, before a Deployment is chosen,
 * so a request that cannot succeed never occupies one. Which prompts the model takes is
 * `checkSegmentPrompt`'s, at enqueue, where the model's declaration is in hand.
 */
export function buildSegmentRequest(params: {
  tenantId: string;
  jobId: string;
  request: StoredSegmentRequest;
  imageUri: string;
  resultPrefix: string;
}): SegmentRequest {
  const { request } = params;
  const input: SegmentRequest["input"] = { imageUri: params.imageUri };
  if (request.text !== undefined) {
    if (typeof request.text !== "string" || !request.text.trim()) {
      throw new SegmentContractError("text must be a non-empty string");
    }
    if (request.text.trim().length > SEGMENT_LIMITS.maxPromptChars) {
      throw new SegmentContractError(
        `text must be at most ${SEGMENT_LIMITS.maxPromptChars} characters`,
      );
    }
    input.text = request.text.trim();
  }
  const boxes = request.boxes ?? [];
  if (!Array.isArray(boxes) || boxes.length > SEGMENT_LIMITS.maxBoxes) {
    throw new SegmentContractError(
      `boxes must be at most ${SEGMENT_LIMITS.maxBoxes} boxes`,
    );
  }
  boxes.forEach((b, i) => {
    numberIn(b?.x, `boxes[${i}].x`, 0, 100_000);
    numberIn(b?.y, `boxes[${i}].y`, 0, 100_000);
    const w = numberIn(b?.width, `boxes[${i}].width`, 0, 100_000);
    const h = numberIn(b?.height, `boxes[${i}].height`, 0, 100_000);
    if (w <= 0 || h <= 0) {
      throw new SegmentContractError(
        `boxes[${i}] must have a positive width and height`,
      );
    }
    if (
      b.label !== undefined &&
      b.label !== "positive" &&
      b.label !== "negative"
    ) {
      throw new SegmentContractError(
        `boxes[${i}].label must be positive or negative`,
      );
    }
  });
  const points = request.points ?? [];
  if (!Array.isArray(points) || points.length > SEGMENT_LIMITS.maxPoints) {
    throw new SegmentContractError(
      `points must be at most ${SEGMENT_LIMITS.maxPoints} points`,
    );
  }
  points.forEach((pt, i) => {
    numberIn(pt?.x, `points[${i}].x`, 0, 100_000);
    numberIn(pt?.y, `points[${i}].y`, 0, 100_000);
    if (
      pt.label !== undefined &&
      pt.label !== "positive" &&
      pt.label !== "negative"
    ) {
      throw new SegmentContractError(
        `points[${i}].label must be positive or negative`,
      );
    }
  });
  if (points.length) {
    input.points = points.map((pt) => ({
      x: pt.x,
      y: pt.y,
      label: pt.label ?? "positive",
    }));
  }
  if (boxes.length) {
    input.boxes = boxes.map((b) => ({
      x: b.x,
      y: b.y,
      width: b.width,
      height: b.height,
      label: b.label ?? "positive",
    }));
  }
  const options: SegmentRequest["options"] = {};
  const o = request.options ?? {};
  const unknown = Object.keys(o).filter(
    (k) => !["threshold", "maskThreshold", "maxInstances"].includes(k),
  );
  if (unknown.length)
    throw new SegmentContractError(`unknown options: ${unknown.join(", ")}`);
  if (o.threshold !== undefined)
    options.threshold = numberIn(o.threshold, "threshold", 0, 1);
  if (o.maskThreshold !== undefined) {
    options.maskThreshold = numberIn(o.maskThreshold, "maskThreshold", 0, 1);
  }
  if (o.maxInstances !== undefined) {
    options.maxInstances = integerIn(
      o.maxInstances,
      "maxInstances",
      1,
      SEGMENT_LIMITS.maxInstances,
    );
  }
  return {
    schema: SEGMENT_REQUEST_SCHEMA,
    tenantId: params.tenantId,
    jobId: params.jobId,
    input,
    options,
    output: { resultPrefix: params.resultPrefix },
  };
}

export interface SegmentMask {
  uri: string;
  bucket: string;
  key: string;
  width: number;
  height: number;
  area: number;
  sizeBytes: number;
  sha256: string;
}

export interface SegmentInstance {
  score: number;
  box: { x: number; y: number; width: number; height: number };
  mask: SegmentMask;
}

export interface SegmentResult {
  family?: "sam2" | "sam3";
  mode?: "concept" | "objects" | "auto";
  width: number;
  height: number;
  instances: SegmentInstance[];
  found: number;
  threshold: number;
  maskThreshold: number;
  computeSeconds?: number;
  provenance: Record<string, unknown>;
}

function splitS3(uri: string): { bucket: string; key: string } | null {
  const match = /^s3:\/\/([^/]+)\/(.+)$/.exec(uri);
  return match ? { bucket: match[1]!, key: match[2]! } : null;
}

/** Validate `result.json` against the job's own result prefix. */
export function parseSegmentResult(
  raw: unknown,
  resultPrefix: string,
): SegmentResult {
  const prefix = splitS3(
    resultPrefix.endsWith("/") ? resultPrefix : `${resultPrefix}/`,
  );
  if (!prefix)
    throw new SegmentContractError(
      `not an s3:// result prefix: ${resultPrefix}`,
    );
  if (typeof raw !== "object" || raw === null) {
    throw new SegmentContractError("result.json is not an object");
  }
  const r = raw as Record<string, unknown>;
  if (r.schema !== SEGMENT_RESULT_SCHEMA) {
    throw new SegmentContractError(`result.json schema is ${String(r.schema)}`);
  }
  const width = integerIn(r.width, "result.json width", 1, 16_384);
  const height = integerIn(r.height, "result.json height", 1, 16_384);
  if (
    !Array.isArray(r.instances) ||
    r.instances.length > SEGMENT_LIMITS.maxInstances
  ) {
    throw new SegmentContractError(
      `result.json must list at most ${SEGMENT_LIMITS.maxInstances} instances`,
    );
  }
  const instances = r.instances.map((value, index): SegmentInstance => {
    const at = `result.json instances[${index}]`;
    const inst = (
      typeof value === "object" && value !== null ? value : {}
    ) as Record<string, unknown>;
    const box = (inst.box ?? {}) as Record<string, unknown>;
    const mask = (inst.mask ?? {}) as Record<string, unknown>;
    const loc = typeof mask.uri === "string" ? splitS3(mask.uri) : null;
    if (
      !loc ||
      loc.bucket !== prefix.bucket ||
      !loc.key.startsWith(prefix.key) ||
      loc.key.includes("..")
    ) {
      throw new SegmentContractError(
        `${at}.mask is not under the job's result prefix`,
      );
    }
    if (mask.contentType !== "image/png") {
      throw new SegmentContractError(`${at}.mask is not image/png`);
    }
    if (
      typeof mask.sha256 !== "string" ||
      !/^[0-9a-f]{64}$/.test(mask.sha256)
    ) {
      throw new SegmentContractError(`${at}.mask.sha256 is not a SHA-256`);
    }
    const maskWidth = integerIn(mask.width, `${at}.mask.width`, 1, 16_384);
    const maskHeight = integerIn(mask.height, `${at}.mask.height`, 1, 16_384);
    if (maskWidth !== width || maskHeight !== height) {
      throw new SegmentContractError(
        `${at}.mask is not the source image's size`,
      );
    }
    const bx = numberIn(box.x, `${at}.box.x`, 0, width);
    const by = numberIn(box.y, `${at}.box.y`, 0, height);
    const bw = numberIn(box.width, `${at}.box.width`, 0, width - bx);
    const bh = numberIn(box.height, `${at}.box.height`, 0, height - by);
    return {
      score: numberIn(inst.score, `${at}.score`, 0, 1),
      box: { x: bx, y: by, width: bw, height: bh },
      mask: {
        uri: mask.uri as string,
        bucket: loc.bucket,
        key: loc.key,
        width: maskWidth,
        height: maskHeight,
        area: integerIn(mask.area, `${at}.mask.area`, 0, width * height),
        sizeBytes: integerIn(
          mask.sizeBytes,
          `${at}.mask.sizeBytes`,
          1,
          MAX_MASK_BYTES,
        ),
        sha256: mask.sha256,
      },
    };
  });
  const family =
    r.family === "sam2" || r.family === "sam3" ? r.family : undefined;
  const mode =
    r.mode === "concept" || r.mode === "objects" || r.mode === "auto"
      ? r.mode
      : undefined;
  return {
    ...(family ? { family } : {}),
    ...(mode ? { mode } : {}),
    width,
    height,
    instances,
    found: integerIn(
      r.found ?? instances.length,
      "result.json found",
      0,
      100_000,
    ),
    threshold: numberIn(r.threshold, "result.json threshold", 0, 1),
    maskThreshold: numberIn(r.maskThreshold, "result.json maskThreshold", 0, 1),
    ...(typeof r.computeSeconds === "number" && r.computeSeconds >= 0
      ? { computeSeconds: r.computeSeconds }
      : {}),
    provenance:
      typeof r.provenance === "object" && r.provenance !== null
        ? (r.provenance as Record<string, unknown>)
        : {},
  };
}
