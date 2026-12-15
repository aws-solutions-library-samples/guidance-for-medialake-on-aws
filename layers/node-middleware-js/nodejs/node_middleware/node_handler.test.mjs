/**
 * Tests for `nodeHandler` — the JS peer of the Python `@node_handler`.
 *
 * These assert the OBSERVABLE contract: what the wrapper persists, what it
 * emits, how it fails, and what it returns. That framing is deliberate. The
 * defect that motivated this work was invisible to every response-shape
 * assertion: the node returned success, its documents really existed in S3, the
 * step row was present — and the step inspector was empty, because nothing
 * reported what had been written.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test node_handler.test.mjs
 */

import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";

import {
    DATA_BUCKET,
    EXEC_PREFIX,
    INSTANCE_ID,
    installHarness,
    makeEvent,
    uriFor,
} from "./harness.mjs";

const { nodeHandler, NodeOutput, NodePermanentError, NodeContractError } = await import(
    "./index.ts"
);

let h;
beforeEach(() => {
    h = installHarness();
});
afterEach(() => {
    h.restore();
});

const NODE_PREFIX = `nodes/${INSTANCE_ID}/`;
const OUTPUT_URI = uriFor(`${NODE_PREFIX}output.json`);
const METADATA_URI = uriFor(`${NODE_PREFIX}metadata.json`);
const CONFIG_URI = uriFor(`${NODE_PREFIX}resolved-config.json`);
const ERROR_URI = uriFor(`${NODE_PREFIX}error.json`);
const INPUT_URI = uriFor(`${NODE_PREFIX}input.json`);

// ---------------------------------------------------------------------------
// The slim response — what the ASL ResultSelector reads
// ---------------------------------------------------------------------------

describe("nodeHandler — the SFN response", () => {
    it("returns payload_uri / status / correlation_id, not the payload", async () => {
        const handler = nodeHandler(async () => ({ big: "x".repeat(1000) }));
        const response = await handler(makeEvent());

        assert.deepEqual(Object.keys(response).sort(), [
            "correlation_id",
            "payload_uri",
            "status",
        ]);
        assert.equal(response.payload_uri, OUTPUT_URI);
        assert.equal(response.status, "completed");
        assert.equal(response.correlation_id, "corr-1");
        // Node data must never ride in SFN state.
        assert.equal(JSON.stringify(response).includes("xxxx"), false);
    });

    it("payload_uri is the URI the ASL ResultSelector reads", async () => {
        // $.Payload.payload_uri — the generated ASL depends on this exact key.
        const handler = nodeHandler(async () => ({}));
        const response = await handler(makeEvent());
        assert.match(response.payload_uri, /^s3:\/\/.+\/output\.json$/);
    });
});

// ---------------------------------------------------------------------------
// Persistence
// ---------------------------------------------------------------------------

describe("nodeHandler — persists the step's documents", () => {
    it("writes output.json as the node-IO envelope", async () => {
        const handler = nodeHandler(async () => ({ width: 1920 }));
        await handler(makeEvent());

        const envelope = h.written()[OUTPUT_URI].value;
        // The envelope shape is load-bearing: a downstream node reads our
        // payload via inputs.data. Writing data at the top level silently
        // drops all node-to-node data.
        assert.deepEqual(Object.keys(envelope).sort(), [
            "artifacts",
            "data",
            "source_handle",
            "source_instance_id",
        ]);
        assert.deepEqual(envelope.data, { width: 1920 });
        assert.equal(envelope.source_instance_id, INSTANCE_ID);
    });

    it("writes metadata.json carrying the node run identity", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent());

        const metadata = h.written()[METADATA_URI].value;
        assert.equal(metadata.instance_id, INSTANCE_ID);
        assert.equal(metadata.status, "completed");
        assert.equal(typeof metadata.node_run_id, "string");
        assert.equal(typeof metadata.duration_ms, "number");
    });

    it("writes resolved-config.json — the config the handler actually ran with", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent({ config: { probe_bytes: 1024, mode: "fast" } }));

        assert.deepEqual(h.written()[CONFIG_URI].value, { probe_bytes: 1024, mode: "fast" });
    });

    it("writes resolved-config.json on the FAILURE path too", async () => {
        // "What did this parameter resolve to?" is most valuable precisely
        // when the step failed.
        const handler = nodeHandler(async () => {
            throw new NodePermanentError("nope");
        });
        await assert.rejects(() => handler(makeEvent({ config: { mode: "fast" } })));

        assert.deepEqual(h.written()[CONFIG_URI].value, { mode: "fast" });
    });

    it("writes error.json in the contract shape on failure", async () => {
        const handler = nodeHandler(async () => {
            throw new NodePermanentError("bad input");
        });
        await assert.rejects(() => handler(makeEvent()));

        const errorDoc = h.written()[ERROR_URI].value;
        assert.equal(errorDoc.class, "NodePermanentError");
        assert.equal(errorDoc.message, "bad input");
        assert.equal(errorDoc.classified, true);
        assert.equal(errorDoc.context.instance_id, INSTANCE_ID);
        assert.deepEqual(Object.keys(errorDoc).sort(), ["class", "classified", "context", "message"]);
    });

    it("writes NO output.json when the handler failed", async () => {
        const handler = nodeHandler(async () => {
            throw new Error("boom");
        });
        await assert.rejects(() => handler(makeEvent()));
        assert.equal(OUTPUT_URI in h.written(), false);
    });

    it("stamps the correlation id on every object it writes", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent());
        for (const [uri, put] of Object.entries(h.written())) {
            assert.equal(put.metadata["x-correlation-id"], "corr-1", `missing on ${uri}`);
        }
    });
});

// ---------------------------------------------------------------------------
// Artifacts
// ---------------------------------------------------------------------------

describe("nodeHandler — artifacts", () => {
    it("uploads byte artifacts under the node's artifacts/ prefix, typed by name", async () => {
        const bytes = new Uint8Array([0xff, 0xd8, 0xff, 0xe0]);
        const handler = nodeHandler(
            async () => new NodeOutput({ data: {}, artifacts: { "frame.jpg": bytes } }),
        );
        await handler(makeEvent());

        const artifactUri = uriFor(`${NODE_PREFIX}artifacts/frame.jpg`);
        const written = h.written()[artifactUri];
        assert.ok(written, "artifact was not uploaded");
        // The content type is what lets the UI pick a viewer by what the file
        // actually IS instead of guessing from an extension at read time.
        assert.equal(written.contentType, "image/jpeg");
        assert.deepEqual([...written.value], [...bytes]);
    });

    it("reports uploaded artifacts with content type and size on the event", async () => {
        const bytes = new Uint8Array([1, 2, 3, 4, 5]);
        const handler = nodeHandler(
            async () => new NodeOutput({ artifacts: { "proxy.webp": bytes } }),
        );
        await handler(makeEvent());

        const [artifact] = h.detailOf("NodeRunCompleted").artifacts;
        assert.equal(artifact.name, "proxy.webp");
        assert.equal(artifact.role, "artifact");
        assert.equal(artifact.content_type, "image/webp");
        assert.equal(artifact.size_bytes, 5);
    });

    it("records a string artifact by reference without uploading", async () => {
        const handler = nodeHandler(
            async () =>
                new NodeOutput({ artifacts: { "proxy.mp3": "s3://derived/a/proxy.mp3" } }),
        );
        await handler(makeEvent());

        const [artifact] = h.detailOf("NodeRunCompleted").artifacts;
        assert.equal(artifact.s3_uri, "s3://derived/a/proxy.mp3");
        // Type and size are the reader's job for a by-reference artifact —
        // guessing them here would be inventing facts.
        assert.equal("content_type" in artifact, false);
        assert.equal("size_bytes" in artifact, false);
    });

    it("lists artifacts in the output envelope so downstream nodes can find them", async () => {
        const handler = nodeHandler(
            async () => new NodeOutput({ artifacts: { "a.webp": new Uint8Array([1]) } }),
        );
        await handler(makeEvent());
        assert.deepEqual(h.written()[OUTPUT_URI].value.artifacts, {
            "a.webp": uriFor(`${NODE_PREFIX}artifacts/a.webp`),
        });
    });

    it("reports essence published via publishManagedBytes on the event", async () => {
        // The staged copy must reach the step row's artifacts — that is what
        // makes it visible without the step-evidence discover=true sweep.
        const handler = nodeHandler(async (ctx) => {
            await ctx.s3.publishManagedBytes({
                instanceId: ctx.instance_id,
                name: "thumb.webp",
                body: new Uint8Array([1, 2, 3]),
                contentType: "image/webp",
                destinationUri: "s3://derived-bucket/tenant/t/assets/a/representations/r/v1/thumb.webp",
            });
            return new NodeOutput({ data: {} });
        });
        await handler(makeEvent());
        const [artifact] = h.detailOf("NodeRunCompleted").artifacts;
        assert.equal(artifact.name, "thumb.webp");
        assert.equal(artifact.role, "artifact");
        assert.equal(artifact.s3_uri, uriFor(`${NODE_PREFIX}artifacts/thumb.webp`));
        assert.equal(artifact.content_type, "image/webp");
        assert.equal(artifact.size_bytes, 3);
    });

    it("does not duplicate a published artifact also returned as an output artifact", async () => {
        const handler = nodeHandler(async (ctx) => {
            await ctx.s3.publishManagedBytes({
                instanceId: ctx.instance_id,
                name: "thumb.webp",
                body: new Uint8Array([1]),
                contentType: "image/webp",
                destinationUri: "s3://derived-bucket/tenant/t/assets/a/representations/r/v1/thumb.webp",
            });
            return new NodeOutput({
                data: {},
                artifacts: { "thumb.webp": ctx.s3.nodeArtifactUri(ctx.instance_id, "thumb.webp") },
            });
        });
        await handler(makeEvent());
        const uris = h.detailOf("NodeRunCompleted").artifacts.map((a) => a.s3_uri);
        assert.equal(uris.length, new Set(uris).size, `duplicates: ${uris}`);
    });

    it("resolves {{nodes.*}} config variables before the handler runs", async () => {
        // The JS runtime peer of Python's `{{nodes.*}}` config-variable resolution. Manifests declared
        // supports_variables for years while the JS runtime passed every
        // reference through verbatim — this pins the fix at the handler level.
        h.s3.seed(uriFor("nodes/n_upstream/output.json"), {
            data: { asset_id: "a-42", proxy: { uri: "s3://d/p.webp" } },
            source_instance_id: "n_upstream",
            source_handle: "",
            artifacts: {},
        });
        let seenConfig = null;
        const handler = nodeHandler(async (ctx) => {
            seenConfig = ctx.config;
            return new NodeOutput({ data: {} });
        });
        await handler(
            makeEvent({
                aliases: { upstream: "n_upstream" },
                config: {
                    asset_id: "{{nodes.upstream.output.asset_id}}",
                    source_uri: "{{nodes.upstream.output.proxy.uri}}",
                    plain: "untouched",
                },
            }),
        );
        assert.equal(seenConfig.asset_id, "a-42");
        assert.equal(seenConfig.source_uri, "s3://d/p.webp");
        assert.equal(seenConfig.plain, "untouched");
        // resolved-config.json records what the handler actually ran with.
        assert.equal(h.written()[CONFIG_URI].value.asset_id, "a-42");
    });

    it("rejects an artifact that is neither bytes nor an s3 URI", async () => {
        const handler = nodeHandler(
            async () => new NodeOutput({ artifacts: { bad: { not: "bytes" } } }),
        );
        await assert.rejects(() => handler(makeEvent()), /must be bytes/);
    });
});

// ---------------------------------------------------------------------------
// Input resolution (own input and fan-in)
// ---------------------------------------------------------------------------

describe("nodeHandler — resolves inputs from S3", () => {
    it("reads this node's own seeded input.json and records the input role", async () => {
        h.s3.seed(INPUT_URI, {
            data: { source_uri: "s3://in/a.mp4" },
            source_instance_id: "trigger",
        });
        let seen;
        const handler = nodeHandler(async (_ctx, inputs) => {
            seen = inputs;
            return {};
        });
        await handler(makeEvent());

        assert.equal(seen.data.source_uri, "s3://in/a.mp4");
        assert.equal(seen.source_instance_id, "trigger");
        // The Input tab appears only when the read actually succeeded.
        assert.equal(h.detailOf("NodeRunCompleted").document_uris.input, INPUT_URI);
    });

    it("omits the input role entirely when there is no input.json", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent());
        assert.equal("input" in h.detailOf("NodeRunCompleted").document_uris, false);
    });

    it("assembles fan-in inputs keyed by upstream alias", async () => {
        h.s3.seed(uriFor("nodes/up_a/output.json"), { data: { a: 1 } });
        h.s3.seed(uriFor("nodes/up_b/output.json"), { data: { b: 2 } });

        let seen;
        const handler = nodeHandler(async (_ctx, inputs) => {
            seen = inputs;
            return {};
        });
        await handler(
            makeEvent({
                input_sources: [
                    { instance_id: "up_a", alias: "left" },
                    { instance_id: "up_b", alias: "right" },
                ],
            }),
        );

        assert.deepEqual(Object.keys(seen.inputs).sort(), ["left", "right"]);
        assert.deepEqual(seen.inputs.right.data, { b: 2 });
        // The PRIMARY source (index 0) drives the top-level fields so
        // single-input handlers are unaffected by fan-in.
        assert.deepEqual(seen.data, { a: 1 });
        assert.equal(seen.source_instance_id, "up_a");
    });

    it("tolerates a missing upstream output.json", async () => {
        h.s3.seed(uriFor("nodes/up_a/output.json"), { data: { a: 1 } });
        let seen;
        const handler = nodeHandler(async (_ctx, inputs) => {
            seen = inputs;
            return {};
        });
        await handler(
            makeEvent({
                input_sources: [{ instance_id: "up_a" }, { instance_id: "never_ran" }],
            }),
        );
        assert.deepEqual(Object.keys(seen.inputs), ["up_a"]);
    });
});

// ---------------------------------------------------------------------------
// Failure semantics — no-swallow
// ---------------------------------------------------------------------------

describe("nodeHandler — failure THROWS a class-named error", () => {
    it("rethrows the contract class so SFN Retry/Catch can match on it", async () => {
        const handler = nodeHandler(async () => {
            throw new NodePermanentError("deterministic");
        });
        // A node that swallowed its failure and returned a success payload
        // would be invisible to the ASL's Retry/Catch blocks — the state
        // machine would carry on as though the step had worked.
        await assert.rejects(() => handler(makeEvent()), (err) => {
            assert.equal(err.name, "NodePermanentError");
            assert.equal(err.message, "deterministic");
            return true;
        });
    });

    it("classifies an unrecognised throw as NodeExecutionError", async () => {
        const handler = nodeHandler(async () => {
            throw new Error("something odd");
        });
        await assert.rejects(() => handler(makeEvent()), (err) => {
            assert.equal(err.name, "NodeExecutionError");
            return true;
        });
    });

    it("preserves the original error instance when it is already the class", async () => {
        const original = new NodePermanentError("original");
        const handler = nodeHandler(async () => {
            throw original;
        });
        await assert.rejects(() => handler(makeEvent()), (err) => {
            assert.equal(err, original, "the original stack must survive");
            return true;
        });
    });

    it("missing identity fields fail as a non-retryable contract error", async () => {
        const handler = nodeHandler(async () => ({}));
        await assert.rejects(
            () => handler({ context: { pipeline_id: "p" } }),
            (err) => {
                assert.equal(err.name, "NodeContractError");
                assert.match(err.message, /Missing required context fields/);
                return true;
            },
        );
    });

    it("a handler-declared status=failed is a permanent failure, not a success", async () => {
        const handler = nodeHandler(
            async () => new NodeOutput({ status: "failed", error: "declared" }),
        );
        await assert.rejects(() => handler(makeEvent()), (err) => {
            assert.equal(err.name, "NodePermanentError");
            return true;
        });
        const detail = h.detailOf("NodeRunCompleted");
        assert.equal(detail.status, "failed");
        assert.equal(detail.error.detail.declared, true);
    });

    it("reports the failure on NodeRunCompleted BEFORE throwing", async () => {
        // Ordering matters: if the throw came first the evidence would never
        // be emitted and a failed step would look like it never ran.
        const handler = nodeHandler(async () => {
            throw new NodePermanentError("boom");
        });
        await assert.rejects(() => handler(makeEvent()));

        const detail = h.detailOf("NodeRunCompleted");
        assert.equal(detail.status, "failed");
        assert.equal(detail.error.code, "NodePermanentError");
        assert.ok(detail.document_uris.error.endsWith("error.json"));
        assert.ok(detail.document_uris.config.endsWith("resolved-config.json"));
    });

    it("a failed output write becomes a real failure, not a silent success", async () => {
        // The downstream node would have nothing to read, so reporting success
        // here would strand the pipeline while claiming it worked.
        h.s3.putObject = async (params) => {
            if (params.key.endsWith("output.json")) throw new Error("s3 down");
        };
        const handler = nodeHandler(async () => ({ ok: true }));
        await assert.rejects(() => handler(makeEvent()));
        assert.equal(h.detailOf("NodeRunCompleted").status, "failed");
    });
});

// ---------------------------------------------------------------------------
// Evidence on NodeRunCompleted
// ---------------------------------------------------------------------------

describe("nodeHandler — reports its evidence", () => {
    it("reports every persisted document role", async () => {
        h.s3.seed(INPUT_URI, { data: {} });
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent({ config: { a: 1 } }));

        assert.deepEqual(Object.keys(h.detailOf("NodeRunCompleted").document_uris).sort(), [
            "config",
            "input",
            "metadata",
            "output",
        ]);
    });

    it("always reports Lambda compute, so a node that meters nothing is not free", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent());

        const units = h.detailOf("NodeRunCompleted").metered_units;
        assert.deepEqual(units.map((u) => u.unit).sort(), ["gb-second", "request"]);
        assert.equal(
            units.every((u) => u.quantity > 0),
            true,
        );
    });

    it("reports units the node metered itself, ahead of compute", async () => {
        const handler = nodeHandler(async (ctx) => {
            ctx.cost.record("mediaconvert", "minute", 0.5);
            return {};
        });
        await handler(makeEvent());

        const units = h.detailOf("NodeRunCompleted").metered_units;
        assert.equal(units[0].service, "mediaconvert");
        assert.equal(units.length, 3);
    });

    it("emits NodeRunStarted before the handler body runs", async () => {
        let startedSeenInsideHandler = 0;
        const handler = nodeHandler(async () => {
            startedSeenInsideHandler = h.detailsOf("NodeRunStarted").length;
            return {};
        });
        await handler(makeEvent());
        assert.equal(startedSeenInsideHandler, 1);
    });

    it("both events share one node_run_id", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent());
        assert.equal(
            h.detailOf("NodeRunStarted").node_run_id,
            h.detailOf("NodeRunCompleted").node_run_id,
        );
    });

    it("carries step_name and the redrive epoch as attempt", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent({ step_name: "analyze", redrive_epoch: 2, retry_attempt: 5 }));

        const detail = h.detailOf("NodeRunCompleted");
        assert.equal(detail.step_name, "analyze");
        // attempt is the REDRIVE EPOCH — the step-row ATTEMPT# key the
        // lifecycle writer also uses. Using the retry counter here would put
        // status on one row and evidence on another.
        assert.equal(detail.attempt, 2);
        assert.equal(detail.retry_count, 5);
    });
});

// ---------------------------------------------------------------------------
// Context surface
// ---------------------------------------------------------------------------

describe("nodeHandler — the injected NodeContext", () => {
    it("exposes the identity, buckets, prefix and helpers a node needs", async () => {
        let ctx;
        const handler = nodeHandler(async (received) => {
            ctx = received;
            return {};
        });
        await handler(makeEvent({ derived_bucket: "ml2-dev-derived" }), {
            awsRequestId: "req-42",
        });

        assert.equal(ctx.tenant_id, "tenant-a");
        assert.equal(ctx.step_name, "source_media_info");
        assert.equal(ctx.data_bucket, DATA_BUCKET);
        assert.equal(ctx.derived_bucket, "ml2-dev-derived");
        assert.equal(ctx.execution_prefix, EXEC_PREFIX);
        assert.equal(ctx.lambda_request_id, "req-42");
        assert.equal(typeof ctx.node_run_id, "string");
        assert.equal(typeof ctx.logger.info, "function");
        assert.equal(typeof ctx.cost.record, "function");
        assert.equal(typeof ctx.s3.getBytes, "function");
        assert.ok(ctx.assets);
        assert.ok(ctx.models);
    });

    it("uses the ASL-supplied execution prefix, not one derived from pipeline_id", async () => {
        // The ASL may carry a DISPLAY name in pipeline_id, in which case a
        // derived prefix points somewhere the trigger never seeded.
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent({ pipeline_id: "ml2-dev-pipeline-display-name" }));
        assert.ok(OUTPUT_URI in h.written(), "wrote outside the seeded prefix");
    });

    it("exposes the task token for callback states", async () => {
        let ctx;
        const handler = nodeHandler(async (received) => {
            ctx = received;
            return {};
        });
        // `.waitForTaskToken` injects taskToken at the TOP level of the event.
        await handler(makeEvent({}, { taskToken: "tok-1" }));
        assert.equal(ctx.task_token, "tok-1");
    });

    it("accepts a flat event for direct/manual invocation", async () => {
        let ctx;
        const handler = nodeHandler(async (received) => {
            ctx = received;
            return {};
        });
        const nested = makeEvent();
        await handler({ ...nested.context });
        assert.equal(ctx.tenant_id, "tenant-a");
    });
});

// ---------------------------------------------------------------------------
// Handler return coercion + routing key
// ---------------------------------------------------------------------------

describe("nodeHandler — return value coercion", () => {
    it("treats a plain object as data", async () => {
        const handler = nodeHandler(async () => ({ a: 1 }));
        await handler(makeEvent());
        assert.deepEqual(h.written()[OUTPUT_URI].value.data, { a: 1 });
    });

    it("treats null/undefined as empty data", async () => {
        for (const value of [null, undefined]) {
            h.restore();
            h = installHarness();
            const handler = nodeHandler(async () => value);
            await handler(makeEvent());
            assert.deepEqual(h.written()[OUTPUT_URI].value.data, {});
        }
    });

    it("wraps a scalar under `value`", async () => {
        const handler = nodeHandler(async () => 42);
        await handler(makeEvent());
        assert.deepEqual(h.written()[OUTPUT_URI].value.data, { value: 42 });
    });

    it("surfaces a valid routing key as routed_to and source_handle", async () => {
        const handler = nodeHandler(async () => new NodeOutput({ routingKey: "branch_a" }));
        const response = await handler(makeEvent());
        assert.equal(response.routed_to, "branch_a");
        assert.equal(h.written()[OUTPUT_URI].value.source_handle, "branch_a");
    });

    it("omits routed_to when no routing key was set", async () => {
        const handler = nodeHandler(async () => ({}));
        const response = await handler(makeEvent());
        assert.equal("routed_to" in response, false);
    });

    it("ignores a routingKey on a plain object return", async () => {
        // Only NodeOutput declares control fields. Reading them off an
        // arbitrary data object would make any payload key named `routingKey`
        // silently steer the pipeline.
        const handler = nodeHandler(async () => ({ routingKey: "branch_a" }));
        const response = await handler(makeEvent());
        assert.equal("routed_to" in response, false);
        assert.equal(h.written()[OUTPUT_URI].value.data.routingKey, "branch_a");
    });

    for (const bad of ["Upper", "has space", "bang!", "x".repeat(65), ""]) {
        it(`rejects an invalid routing key ${JSON.stringify(bad)} as non-retryable`, async () => {
            const handler = nodeHandler(async () => new NodeOutput({ routingKey: bad }));
            await assert.rejects(() => handler(makeEvent()), (err) => {
                assert.equal(err.name, "NodeContractError");
                return true;
            });
        });
    }

    it("accepts a 64-character routing key", async () => {
        const key = "a".repeat(64);
        const handler = nodeHandler(async () => new NodeOutput({ routingKey: key }));
        assert.equal((await handler(makeEvent())).routed_to, key);
    });
});

// ---------------------------------------------------------------------------
// Best-effort guarantees
// ---------------------------------------------------------------------------

describe("nodeHandler — observability is best-effort", () => {
    it("a throwing event transport never breaks a successful run", async () => {
        const { setEventTransport } = await import("./index.ts");
        setEventTransport(async () => {
            throw new Error("eventbridge down");
        });
        const handler = nodeHandler(async () => ({ ok: true }));
        const response = await handler(makeEvent());
        assert.equal(response.status, "completed");
    });

    it("a failed resolved-config write never breaks the run", async () => {
        const realPut = h.s3.putObject.bind(h.s3);
        h.s3.putObject = async (params) => {
            if (params.key.endsWith("resolved-config.json")) throw new Error("denied");
            return realPut(params);
        };
        const handler = nodeHandler(async () => ({ ok: true }));
        const response = await handler(makeEvent());
        assert.equal(response.status, "completed");
        assert.equal("config" in h.detailOf("NodeRunCompleted").document_uris, false);
    });

    it("skips persistence entirely when no data bucket is wired", async () => {
        const savedPipeline = process.env.RUNTIME_DATA_BUCKET;
        const savedData = process.env.DATA_BUCKET;
        delete process.env.RUNTIME_DATA_BUCKET;
        delete process.env.DATA_BUCKET;
        try {
            const handler = nodeHandler(async () => ({ ok: true }));
            const response = await handler(makeEvent({ data_bucket: undefined }));
            assert.equal(response.status, "completed");
            assert.equal(response.payload_uri, "");
            assert.deepEqual(h.s3.puts, []);
        } finally {
            if (savedPipeline !== undefined) process.env.RUNTIME_DATA_BUCKET = savedPipeline;
            if (savedData !== undefined) process.env.DATA_BUCKET = savedData;
        }
    });
});
