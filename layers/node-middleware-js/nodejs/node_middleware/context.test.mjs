/**
 * Tests for the service accessors the middleware wires onto `NodeContext`, and
 * for the layer's public export surface.
 *
 * The context's identity/persistence/evidence behaviour is covered by
 * `node_handler.test.mjs`, which drives the real wrapper. This suite is
 * deliberately narrow: it checks the things a node author touches directly.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test context.test.mjs
 */

import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";

import { installHarness, makeEvent } from "./harness.mjs";

const middleware = await import("./index.ts");
const { nodeHandler, AssetAccessor, ModelsClient, CostMeter, S3Helpers, NodeOutput } = middleware;

let h;
beforeEach(() => {
    h = installHarness();
});
afterEach(() => {
    h.restore();
});

// ---------------------------------------------------------------------------
// Accessors
// ---------------------------------------------------------------------------

describe("nodeHandler — service accessors on ctx", () => {
    it("wires ctx.assets / ctx.models / ctx.s3 / ctx.cost as real instances", async () => {
        let ctx;
        const handler = nodeHandler(async (received) => {
            ctx = received;
            return {};
        });
        await handler(makeEvent());

        assert.ok(ctx.assets instanceof AssetAccessor);
        assert.ok(ctx.models instanceof ModelsClient);
        assert.ok(ctx.s3 instanceof S3Helpers);
        assert.ok(ctx.cost instanceof CostMeter);
    });

    it("ctx.correlation_id prefers the event's id so a whole run shares one trace", async () => {
        let ctx;
        const handler = nodeHandler(async (received) => {
            ctx = received;
            return {};
        });
        await handler(makeEvent({ correlation_id: "trace-from-trigger" }));
        assert.equal(ctx.correlation_id, "trace-from-trigger");
    });

    it("ctx.correlation_id falls back to the execution id, which is at least stable", async () => {
        let ctx;
        const handler = nodeHandler(async (received) => {
            ctx = received;
            return {};
        });
        await handler(makeEvent({ correlation_id: undefined }));
        assert.equal(ctx.correlation_id, "exec-uuid");
    });

    it("an accessor failure inside the handler is the HANDLER's failure to own", async () => {
        // The middleware does not swallow it: if the node chooses to catch, the
        // run succeeds; if it does not, the run fails class-named.
        const saved = process.env.ASSET_SERVICE_URL;
        process.env.ASSET_SERVICE_URL = "";
        try {
            let caught;
            const handler = nodeHandler(async (ctx) => {
                try {
                    await ctx.assets.resolveSubject("asset-x", { accepts: ["proxy/viewing"] });
                } catch (err) {
                    caught = err;
                }
                return {};
            });
            const response = await handler(makeEvent());

            assert.equal(response.status, "completed");
            assert.ok(caught instanceof Error);
            assert.match(caught.message.toLowerCase(), /asset/);
        } finally {
            if (saved === undefined) delete process.env.ASSET_SERVICE_URL;
            else process.env.ASSET_SERVICE_URL = saved;
        }
    });
});

// ---------------------------------------------------------------------------
// Logger
// ---------------------------------------------------------------------------

describe("nodeHandler — ctx.logger", () => {
    it("emits structured JSON carrying node_run_id, the per-step log correlation key", async () => {
        const lines = [];
        const realWrite = process.stdout.write.bind(process.stdout);
        process.stdout.write = (chunk, ...rest) => {
            lines.push(String(chunk));
            return realWrite(chunk, ...rest);
        };
        try {
            const handler = nodeHandler(async (ctx) => {
                ctx.logger.info("probing", { source: "s3://a/b" });
                return {};
            });
            await handler(makeEvent());
        } finally {
            process.stdout.write = realWrite;
        }

        const parsed = lines
            .map((line) => {
                try {
                    return JSON.parse(line);
                } catch {
                    return null;
                }
            })
            .filter((entry) => entry?.message === "probing");
        assert.equal(parsed.length, 1, "the log line was not emitted as JSON");
        const [entry] = parsed;
        assert.equal(entry.level, "INFO");
        assert.equal(entry.source, "s3://a/b");
        // Without node_run_id a line cannot be attributed to a step — this is
        // what the per-step log correlation filter matches on.
        assert.equal(typeof entry.node_run_id, "string");
        assert.equal(entry.step_name, "source_media_info");
        assert.equal(entry.correlation_id, "corr-1");
    });

    it("never throws on an unserialisable extra", async () => {
        const handler = nodeHandler(async (ctx) => {
            const circular = {};
            circular.self = circular;
            ctx.logger.warn("circular", { circular });
            return {};
        });
        const response = await handler(makeEvent());
        assert.equal(response.status, "completed");
    });
});

// ---------------------------------------------------------------------------
// Public export surface
// ---------------------------------------------------------------------------

describe("index.ts public surface", () => {
    const required = [
        // the wrapper + its data types
        "nodeHandler",
        "NodeOutput",
        // context construction (reused by conformance tests and tooling)
        "buildNodeContext",
        "extractContextBlock",
        "resolveNodeInputs",
        "identityFromContext",
        "createLogger",
        // evidence + events
        "publishNodeRunStarted",
        "publishNodeRunCompleted",
        "setEventTransport",
        // metering
        "CostMeter",
        "lambdaComputeMeters",
        "collectMeteredUnits",
        // errors
        "classifyError",
        "raiseContractError",
        "CONTRACT_ERROR_NAMES",
        "CONTRACT_ERROR_CLASSES",
        // helpers a node author uses
        "guessContentType",
        "S3Helpers",
        "setS3Transport",
        "parseS3Uri",
        "AssetAccessor",
        "ModelsClient",
    ];

    for (const name of required) {
        it(`exports ${name}`, () => {
            assert.ok(middleware[name] !== undefined, `${name} must be exported from index.ts`);
        });
    }

    it("exports the contract error classes", async () => {
        for (const name of middleware.CONTRACT_ERROR_NAMES) {
            assert.equal(typeof middleware[name], "function", `${name} must be exported`);
        }
    });

    it("does NOT export a second way to record step evidence", () => {
        // There is exactly one path: nodeHandler. A parallel recorder API let
        // the two drift once already.
        assert.equal(middleware.beginStepEvidence, undefined);
        assert.equal(middleware.StepEvidence, undefined);
    });

    it("NodeOutput is constructible with sensible defaults", () => {
        const output = new NodeOutput();
        assert.deepEqual(output.data, {});
        assert.deepEqual(output.artifacts, {});
        assert.equal(output.status, "completed");
        assert.equal(output.error, null);
        assert.equal(output.routingKey, null);
    });
});
