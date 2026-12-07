/**
 * The vllm-async contract adapter: the request the image's proxy accepts and the
 * checks on the answer it writes to the output path.
 */

import { describe, expect, it } from "vitest";

import {
  VllmContractError,
  buildVllmRequest,
  parseVllmResult,
} from "../../infra/profiles/vllm-async.js";

const answer = {
  choices: [
    {
      message: { role: "assistant", content: "Paris." },
      finish_reason: "stop",
    },
  ],
  usage: { prompt_tokens: 21, completion_tokens: 3, total_tokens: 24 },
  medialake: { computeSeconds: 0.412, bundleDigest: "a".repeat(64) },
};

describe("buildVllmRequest", () => {
  it("sends text messages with the answer bounded by the package", () => {
    const req = buildVllmRequest(
      [
        { role: "system", content: "Be brief." },
        {
          role: "user",
          content: [{ type: "text", text: "Capital of France?" }],
        },
      ],
      { maxTokens: 100_000, temperature: 0.1 },
      4096,
    );
    expect(req).toEqual({
      messages: [
        { role: "system", content: "Be brief." },
        { role: "user", content: "Capital of France?" },
      ],
      max_tokens: 4096,
      temperature: 0.1,
    });
  });

  it("defaults the answer to 1024 tokens", () => {
    expect(
      buildVllmRequest([{ role: "user", content: "hi" }], {}).max_tokens,
    ).toBe(1024);
  });

  it("refuses no messages, media parts and an oversized prompt", () => {
    expect(() => buildVllmRequest(undefined, {})).toThrow(VllmContractError);
    expect(() =>
      buildVllmRequest(
        [
          {
            role: "user",
            content: [
              { type: "image", ref: { url: "https://x/y.png" } },
            ] as never,
          },
        ],
        {},
      ),
    ).toThrow(/text only/);
    expect(() =>
      buildVllmRequest([{ role: "user", content: "x".repeat(400_001) }], {}),
    ).toThrow(/characters/);
  });
});

describe("parseVllmResult", () => {
  it("reads the text, finish reason, tokens and compute seconds", () => {
    expect(parseVllmResult(answer)).toEqual({
      text: "Paris.",
      finishReason: "stop",
      inputTokens: 21,
      outputTokens: 3,
      computeSeconds: 0.412,
    });
  });

  it.each([
    ["not an object", []],
    ["an engine error", { error: { message: "context too long" } }],
    ["no choices", { ...answer, choices: [] }],
    [
      "two choices",
      { ...answer, choices: [answer.choices[0], answer.choices[0]] },
    ],
    ["no text", { ...answer, choices: [{ message: { content: null } }] }],
    [
      "a bad token count",
      { ...answer, usage: { prompt_tokens: -1, completion_tokens: 3 } },
    ],
    ["no compute time", { ...answer, medialake: {} }],
  ])("refuses %s", (_name, raw) => {
    expect(() => parseVllmResult(raw)).toThrow(VllmContractError);
  });
});
