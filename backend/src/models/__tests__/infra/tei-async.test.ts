/**
 * The tei-async contract adapter against TEI's recorded shapes:
 * `{"inputs": [...]}` in, one float array per input out.
 */

import { describe, expect, it } from "vitest";

import {
  TEI_MAX_ITEMS,
  TeiContractError,
  buildTeiRequest,
  parseTeiResult,
} from "../../infra/profiles/tei-async.js";

const text = (id: string, t: string) => ({
  id,
  modality: "text" as const,
  content: { text: t },
});

describe("buildTeiRequest", () => {
  it("sends every item text in order, truncating past the model limit", () => {
    expect(buildTeiRequest([text("a", "first"), text("b", "second")])).toEqual({
      inputs: ["first", "second"],
      truncate: true,
    });
  });

  it("refuses a non-text item, an empty text and too many items", () => {
    const image = {
      id: "i",
      modality: "image" as const,
      content: { s3Uri: "s3://b/k" },
    };
    expect(() => buildTeiRequest([image])).toThrow(/text only/);
    expect(() => buildTeiRequest([text("a", "")])).toThrow(/no content.text/);
    const many = Array.from({ length: TEI_MAX_ITEMS + 1 }, (_, i) =>
      text(`t${i}`, "x"),
    );
    expect(() => buildTeiRequest(many)).toThrow(TeiContractError);
  });
});

describe("parseTeiResult", () => {
  const v = (n: number) => Array.from({ length: n }, (_, i) => i / n);

  it("accepts one vector per input at the reviewed width", () => {
    expect(parseTeiResult([v(4), v(4)], 2, 4)).toHaveLength(2);
  });

  it("refuses a count, a width or a value that breaks the contract", () => {
    expect(() => parseTeiResult([v(4)], 2, 4)).toThrow(
      /1 vectors for 2 inputs/,
    );
    expect(() => parseTeiResult([v(3)], 1, 4)).toThrow(/3 values, not 4/);
    expect(() => parseTeiResult([[0, 1, null, 2]], 1, 4)).toThrow(/finite/);
    expect(() => parseTeiResult({ error: "x" }, 1, 4)).toThrow(
      /not a JSON array/,
    );
  });
});

describe("parseTeiResponse (tei-cpu-serving 1.1.0)", () => {
  it("reads the envelope's vectors and compute seconds", async () => {
    const { parseTeiResponse } =
      await import("../../infra/profiles/tei-async.js");
    expect(
      parseTeiResponse(
        { embeddings: [[0.1, 0.2]], medialake: { computeSeconds: 0.031 } },
        1,
        2,
      ),
    ).toEqual({ vectors: [[0.1, 0.2]], computeSeconds: 0.031 });
  });

  it("still reads a 1.0.0 image's bare array, with no compute time", async () => {
    const { parseTeiResponse } =
      await import("../../infra/profiles/tei-async.js");
    expect(parseTeiResponse([[0.1, 0.2]], 1, 2)).toEqual({
      vectors: [[0.1, 0.2]],
    });
  });

  it("refuses a bad compute time or a malformed envelope", async () => {
    const { parseTeiResponse, TeiContractError } =
      await import("../../infra/profiles/tei-async.js");
    expect(() =>
      parseTeiResponse(
        { embeddings: [[0.1, 0.2]], medialake: { computeSeconds: -1 } },
        1,
        2,
      ),
    ).toThrow(TeiContractError);
    expect(() => parseTeiResponse({ vectors: [] }, 1, 2)).toThrow(
      TeiContractError,
    );
    expect(() => parseTeiResponse("x", 1, 2)).toThrow(TeiContractError);
  });
});
