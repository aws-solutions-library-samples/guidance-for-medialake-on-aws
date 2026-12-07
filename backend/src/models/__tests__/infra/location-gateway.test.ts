/**
 * The location gateway transport: outside home the Models Service
 * submits, polls and reads through the location's gateway Lambda, never its bucket.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";

const sent: Array<{ FunctionName: string; payload: Record<string, unknown> }> =
  [];
let answer: (payload: Record<string, unknown>) => unknown = () => ({
  ok: true,
  result: {},
});

vi.mock("@aws-sdk/client-lambda", () => ({
  LambdaClient: class {
    async send(command: {
      input: { FunctionName: string; Payload: Uint8Array };
    }) {
      const payload = JSON.parse(
        new TextDecoder().decode(command.input.Payload),
      );
      sent.push({ FunctionName: command.input.FunctionName, payload });
      return {
        Payload: new TextEncoder().encode(JSON.stringify(answer(payload))),
      };
    }
  },
  InvokeCommand: class {
    constructor(public input: unknown) {}
  },
}));

const {
  pollAsyncInference,
  readTargetObject,
  callGateway,
  LocationGatewayError,
} = await import("../../infra/drivers/sagemaker-async.js");

const gateway = {
  functionArn:
    "arn:aws:lambda:eu-central-1:111122223333:function:ml-dev-modelctl-gateway",
  region: "eu-central-1",
};

describe("location gateway transport", () => {
  beforeEach(() => {
    sent.length = 0;
  });

  it("polls through the gateway: pending, then the container acknowledgement", async () => {
    answer = () => ({ ok: true, result: { failure: null, output: null } });
    const submission = {
      outputLocation: "s3://io/models-io/m/async-output/a.out",
      failureLocation: "s3://io/models-io/m/async-failure/a.out",
      resultPrefix: "s3://io/models-io/m/async-output/results/job/",
      gateway,
    };
    expect(await pollAsyncInference(submission)).toEqual({ status: "pending" });
    answer = () => ({
      ok: true,
      result: { failure: null, output: '{"status":"OK"}' },
    });
    expect(await pollAsyncInference(submission)).toMatchObject({
      status: "succeeded",
      resultUri: "s3://io/models-io/m/async-output/results/job/result.json",
    });
    expect(sent[0]!.payload).toMatchObject({ op: "status" });
    expect(sent[0]!.FunctionName).toBe(gateway.functionArn);
  });

  it("reads result objects through gateway fetch", async () => {
    answer = () => ({
      ok: true,
      result: { size: 3, base64: Buffer.from("png").toString("base64") },
    });
    const entry = { gateway } as Parameters<typeof readTargetObject>[0];
    const bytes = await readTargetObject(
      entry,
      "io",
      "models-io/m/x.png",
      1000,
    );
    expect(Buffer.from(bytes).toString()).toBe("png");
    expect(sent[0]!.payload).toMatchObject({
      op: "fetch",
      uri: "s3://io/models-io/m/x.png",
    });
  });

  it("a refusal keeps its code and acceptance", async () => {
    answer = () => ({
      ok: false,
      error: {
        code: "ValidationError",
        message: "no endpoint",
        acceptance: "not_accepted",
      },
    });
    const call = callGateway(gateway, "submit", {});
    await expect(call).rejects.toBeInstanceOf(LocationGatewayError);
    await expect(callGateway(gateway, "submit", {})).rejects.toMatchObject({
      code: "ValidationError",
      acceptance: "not_accepted",
    });
  });
});
