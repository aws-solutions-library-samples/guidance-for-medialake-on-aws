/**
 * The sam-async contract adapter: the request is validated before a Deployment is chosen,
 * and the container's result.json is checked as untrusted before any mask is read.
 */

import { describe, expect, it } from "vitest";

import {
  SEGMENT_LIMITS,
  SegmentContractError,
  buildSegmentRequest,
  checkSegmentPrompt,
  parseSegmentResult,
} from "../../infra/profiles/sam-async.js";

const PREFIX = "s3://io/runtime/sam3/async-output/results/job-1/";
const base = {
  tenantId: "t",
  jobId: "job-1",
  imageUri: "s3://io/in/src",
  resultPrefix: PREFIX,
};

describe("buildSegmentRequest", () => {
  it("builds the container request for a text prompt", () => {
    expect(
      buildSegmentRequest({
        ...base,
        request: { text: " dog ", options: { maxInstances: 5 } },
      }),
    ).toEqual({
      schema: "image.segment-request.v1",
      tenantId: "t",
      jobId: "job-1",
      input: { imageUri: "s3://io/in/src", text: "dog" },
      options: { maxInstances: 5 },
      output: { resultPrefix: PREFIX },
    });
  });

  it("carries points, positive by default", () => {
    const req = buildSegmentRequest({
      ...base,
      request: {
        points: [
          { x: 3, y: 4 },
          { x: 5, y: 6, label: "negative" },
        ],
      },
    });
    expect(req.input.points).toEqual([
      { x: 3, y: 4, label: "positive" },
      { x: 5, y: 6, label: "negative" },
    ]);
    expect(() =>
      buildSegmentRequest({
        ...base,
        request: { points: Array.from({ length: 33 }, () => ({ x: 1, y: 1 })) },
      }),
    ).toThrow("at most 32");
  });

  it("labels boxes positive by default", () => {
    const req = buildSegmentRequest({
      ...base,
      request: { boxes: [{ x: 1, y: 2, width: 3, height: 4 }] },
    });
    expect(req.input.boxes).toEqual([
      { x: 1, y: 2, width: 3, height: 4, label: "positive" },
    ]);
  });

  it.each([
    [{ text: "x".repeat(201) }, "at most 200"],
    [
      { text: "a", boxes: [{ x: 0, y: 0, width: 0, height: 2 }] },
      "positive width",
    ],
    [{ text: "a", options: { maxInstances: 101 } }, "maxInstances"],
    [{ text: "a", options: { steps: 4 } as never }, "unknown options"],
    [{ text: "a", options: { threshold: 2 } }, "threshold"],
  ])("refuses %j", (request, message) => {
    expect(() => buildSegmentRequest({ ...base, request })).toThrow(
      SegmentContractError,
    );
    expect(() => buildSegmentRequest({ ...base, request })).toThrow(message);
  });
});

function result(
  instance: Record<string, unknown> = {},
  extra: Record<string, unknown> = {},
) {
  return {
    schema: "image.segment-result.v1",
    width: 10,
    height: 8,
    instances: [
      {
        score: 0.9,
        box: { x: 1, y: 1, width: 4, height: 3 },
        mask: {
          uri: `${PREFIX}masks/0.png`,
          contentType: "image/png",
          width: 10,
          height: 8,
          area: 12,
          sizeBytes: 50,
          sha256: "a".repeat(64),
        },
        ...instance,
      },
    ],
    found: 3,
    threshold: 0.5,
    maskThreshold: 0.5,
    computeSeconds: 0.42,
    provenance: { image: "sam-serving@1.0.0" },
    ...extra,
  };
}

describe("checkSegmentPrompt", () => {
  const SAM2 = ["box", "point", "auto"] as const;
  const SAM3 = ["text", "box"] as const;
  const box = { x: 0, y: 0, width: 2, height: 2 };

  it("accepts what each family takes", () => {
    expect(() => checkSegmentPrompt({}, SAM2)).not.toThrow();
    expect(() => checkSegmentPrompt({ boxes: [box, box] }, SAM2)).not.toThrow();
    expect(() =>
      checkSegmentPrompt({ boxes: [box], points: [{ x: 1, y: 1 }] }, SAM2),
    ).not.toThrow();
    expect(() => checkSegmentPrompt({ text: "dog" }, SAM3)).not.toThrow();
    expect(() =>
      checkSegmentPrompt(
        { boxes: [{ ...box, label: "negative" }], text: "dog" },
        SAM3,
      ),
    ).not.toThrow();
  });

  it.each([
    [{ text: "dog" }, SAM2, "no text prompt"],
    [
      { boxes: [{ ...box, label: "negative" as const }] },
      SAM2,
      "positive boxes only",
    ],
    [{ boxes: [box, box], points: [{ x: 1, y: 1 }] }, SAM2, "at most one box"],
    [
      { points: [{ x: 1, y: 1, label: "negative" as const }] },
      SAM2,
      "positive point",
    ],
    [{ points: [{ x: 1, y: 1 }] }, SAM3, "no points"],
    [{}, SAM3, "give text"],
    [{ boxes: [{ ...box, label: "negative" as const }] }, SAM3, "give text"],
    [{}, ["box"] as const, "give a prompt"],
  ])("refuses %j for %j", (request, prompts, message) => {
    expect(() => checkSegmentPrompt(request, prompts)).toThrow(message);
  });
});

describe("parseSegmentResult", () => {
  it("accepts the container result", () => {
    const r = parseSegmentResult(result(), PREFIX);
    expect(r.instances[0]!.mask).toMatchObject({
      bucket: "io",
      key: expect.stringContaining("masks/0.png"),
    });
    expect(r).toMatchObject({
      width: 10,
      height: 8,
      found: 3,
      computeSeconds: 0.42,
    });
  });

  it.each([
    [
      {
        mask: { ...result().instances[0]!.mask, uri: "s3://other/masks/0.png" },
      },
      "result prefix",
    ],
    [
      { mask: { ...result().instances[0]!.mask, uri: `${PREFIX}../x.png` } },
      "result prefix",
    ],
    [
      { mask: { ...result().instances[0]!.mask, width: 9 } },
      "source image's size",
    ],
    [{ mask: { ...result().instances[0]!.mask, sha256: "nope" } }, "SHA-256"],
    [{ box: { x: 8, y: 1, width: 4, height: 3 } }, "box.width"],
    [{ score: 1.5 }, "score"],
  ])("refuses an instance %#", (instance, message) => {
    expect(() => parseSegmentResult(result(instance), PREFIX)).toThrow(message);
  });

  it("refuses another schema and too many instances", () => {
    expect(() =>
      parseSegmentResult(result({}, { schema: "x" }), PREFIX),
    ).toThrow("schema");
    const many = Array.from(
      { length: SEGMENT_LIMITS.maxInstances + 1 },
      () => result().instances[0],
    );
    expect(() =>
      parseSegmentResult(result({}, { instances: many }), PREFIX),
    ).toThrow("at most");
  });
});
