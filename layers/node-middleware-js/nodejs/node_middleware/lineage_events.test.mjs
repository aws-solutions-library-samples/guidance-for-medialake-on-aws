/**
 * Tests for NodeRunStarted / NodeRunCompleted lineage emission.
 *
 * Verifies:
 * - nodeHandler emits NodeRunStarted before the user handler runs and
 *   NodeRunCompleted after (success and failure paths)
 * - both events share the same node_run_id (one UUID per invocation) and
 *   carry pipeline identity ({pipelineId, manifestDigest,
 *   pipelineVersion? | draftId?} — exactly one of the last two)
 * - the failed-path NodeRunCompleted carries the contract error block
 *   {code, message, retryable, classified} with code = contract class name
 * - event publishing is best-effort: a throwing transport never breaks the
 *   handler response
 * - JS emissions validate against the SAME contracts/events schemas as
 *   Python's (ajv 8 Ajv2020, draft 2020-12) — one contract, two runtimes.
 *   Falls back to required-field assertions when ajv is not installed
 *   (full validation always runs in the CI contracts conformance suite).
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test lineage_events.test.mjs
 */

import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, existsSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const { nodeHandler, setEventTransport, NodePermanentError } = await import("./index.ts");

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = join(HERE, "..", "..", "..", "..");
const CONTRACTS_DIR = join(REPO_ROOT, "contracts");
const EVENTS_DIR = join(CONTRACTS_DIR, "events");

const MANIFEST_DIGEST = "sha256:" + "a".repeat(64);

function makeEvent(overrides = {}) {
    return {
        execution_id: "exec-lin-001",
        pipeline_id: "pipe-lin-001",
        tenant_id: "tenant-lin",
        node_id: "node-lin-001",
        instance_id: "inst-lin-001",
        version: "1.0.0",
        manifest_digest: MANIFEST_DIGEST,
        pipeline_version: 3,
        config: {},
        inputs: { source: { assetId: "asset-123", representationId: "rep-456" } },
        ...overrides,
    };
}

let captured;
let originalBus;

beforeEach(() => {
    captured = [];
    originalBus = process.env.EVENT_BUS_NAME;
    process.env.EVENT_BUS_NAME = "test-bus";
    setEventTransport(async (entry) => {
        captured.push(entry);
    });
});

afterEach(() => {
    setEventTransport(undefined);
    if (originalBus === undefined) delete process.env.EVENT_BUS_NAME;
    else process.env.EVENT_BUS_NAME = originalBus;
});

function eventsOf(type) {
    return captured.filter((e) => e.detailType === type);
}

function detailsOf(type) {
    return eventsOf(type).map((e) => e.detail);
}

// ---------------------------------------------------------------------------
// 1. Emission ordering + shared node_run_id
// ---------------------------------------------------------------------------

describe("nodeHandler — NodeRunStarted / NodeRunCompleted emission", () => {
    it("emits Started before the handler and Completed after, sharing node_run_id", async () => {
        let startedSeenInsideHandler = 0;

        const handler = nodeHandler(async () => {
            startedSeenInsideHandler = detailsOf("NodeRunStarted").length;
            return { data: { ok: true } };
        });

        const output = await handler(makeEvent());
        assert.equal(output.status, "completed");

        const started = detailsOf("NodeRunStarted");
        const completed = detailsOf("NodeRunCompleted");
        assert.equal(started.length, 1, "exactly one NodeRunStarted");
        assert.equal(completed.length, 1, "exactly one NodeRunCompleted");
        assert.equal(startedSeenInsideHandler, 1, "Started must be emitted before the user handler runs");

        // Same run identity on both (created_by_run_id == node_run_id)
        assert.ok(started[0].node_run_id, "node_run_id must be set");
        assert.equal(started[0].node_run_id, completed[0].node_run_id);
        assert.match(
            started[0].node_run_id,
            /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/,
            "node_run_id is a UUID",
        );
    });

    it("uses source media-lake.pipelines for lineage events (schema const)", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent());

        for (const type of ["NodeRunStarted", "NodeRunCompleted"]) {
            const [entry] = eventsOf(type);
            assert.equal(entry.source, "media-lake.pipelines", `${type} source`);
        }
    });

    it("carries pipeline identity and tenant/node identity", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent());

        for (const evt of [...detailsOf("NodeRunStarted"), ...detailsOf("NodeRunCompleted")]) {
            assert.equal(evt.tenant_id, "tenant-lin");
            assert.deepEqual(evt.pipeline, {
                pipelineId: "pipe-lin-001",
                manifestDigest: MANIFEST_DIGEST,
                pipelineVersion: 3,
            });
            assert.ok(
                !("draftId" in evt.pipeline),
                "pipelineVersion and draftId are mutually exclusive",
            );
            assert.equal(evt.node_id, "node-lin-001");
            assert.equal(evt.node_instance_id, "inst-lin-001");
            assert.equal(evt.node_version, "1.0.0");
            assert.equal(evt.pipeline_run_id, "exec-lin-001");
            assert.ok(evt.correlation_id);
            assert.ok(evt.started_at);
        }
    });

    it("NodeRunStarted carries consumed refs from the CONFIG (by reference only)", async () => {
        // Collected from the config's {{assets.*}} references with the same shape
        // Python's `collect_asset_refs` produces — the shape the lineage projector
        // reads. Published before resolution, so it survives a resolution failure
        // (no Asset Service is configured here, so the run itself fails).
        const handler = nodeHandler(async () => ({}));
        await assert.rejects(
            handler(
                makeEvent({
                    config: { source: "{{assets.asset-123.resolve(accepts=proxy/editing).url}}" },
                }),
            ),
        );

        const [started] = detailsOf("NodeRunStarted");
        assert.deepEqual(started.consumed, [
            { kind: "asset", id: "asset-123", accepts: ["proxy/editing"] },
        ]);
        assert.equal("consumed_inputs" in started, false);
    });

    it("successful NodeRunCompleted: status=succeeded, duration, generated refs, no error", async () => {
        const handler = nodeHandler(async () => ({
            thumbnail: { assetId: "asset-123", representationId: "rep-789" },
        }));
        await handler(makeEvent());

        const [completed] = detailsOf("NodeRunCompleted");
        assert.equal(completed.status, "succeeded");
        assert.ok(!("error" in completed), "no error block on success");
        assert.equal(typeof completed.duration_ms, "number");
        assert.ok(Number.isInteger(completed.duration_ms), "duration_ms is an integer per schema");
        assert.ok(completed.completed_at);
        assert.deepEqual(completed.generated, [
            { kind: "representation", id: "rep-789", asset_id: "asset-123" },
        ]);
    });

    it("failed NodeRunCompleted carries the contract error class", async () => {
        const handler = nodeHandler(async () => {
            throw new NodePermanentError("deterministic failure");
        });
        // The wrapper rethrows class-named so SFN Retry/Catch can see it — the
        // event is still emitted first.
        await assert.rejects(() => handler(makeEvent()), /deterministic failure/);

        const [completed] = detailsOf("NodeRunCompleted");
        assert.equal(completed.status, "failed");
        assert.equal(completed.error.code, "NodePermanentError");
        assert.equal(completed.error.message, "deterministic failure");
        assert.equal(completed.error.retryable, false);
        assert.equal(completed.error.classified, true);
        assert.equal(completed.error.detail.classified, true);
    });

    it("draft runs carry pipeline.draftId and no pipelineVersion", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent({ pipeline_version: undefined, draft_id: "draft-42" }));

        const [started] = detailsOf("NodeRunStarted");
        assert.equal(started.pipeline.draftId, "draft-42");
        assert.ok(!("pipelineVersion" in started.pipeline));
    });

    it("retry_attempt surfaces as retry_count, NOT as attempt", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent({ retry_attempt: 2 }));

        const [started] = detailsOf("NodeRunStarted");
        // `attempt` is the redrive epoch (the step-row ATTEMPT# key), so an
        // in-state retry must NOT move it — otherwise the I/O writer lands on
        // a different step row than the lifecycle writer.
        assert.equal(started.retry_count, 2);
        assert.equal(started.attempt, 0);
    });

    it("redrive_epoch from the event surfaces as attempt", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent({ redrive_epoch: 2 }));

        const [started] = detailsOf("NodeRunStarted");
        assert.equal(started.attempt, 2);
    });

    it("step_name from the event rides every NodeRun event", async () => {
        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent({ step_name: "analyze_image" }));

        const [started] = detailsOf("NodeRunStarted");
        const [completed] = detailsOf("NodeRunCompleted");
        assert.equal(started.step_name, "analyze_image");
        assert.equal(completed.step_name, "analyze_image");
    });

    it("log location rides every NodeRun event", async () => {
        // The reserved runtime env vars are the source of truth for the log
        // group/stream; the request id only exists on the context object.
        const priorGroup = process.env.AWS_LAMBDA_LOG_GROUP_NAME;
        const priorStream = process.env.AWS_LAMBDA_LOG_STREAM_NAME;
        process.env.AWS_LAMBDA_LOG_GROUP_NAME = "/aws/lambda/ml2-dev-pipe-js-node";
        process.env.AWS_LAMBDA_LOG_STREAM_NAME = "2026/07/28/[$LATEST]abcdef";
        try {
            const handler = nodeHandler(async () => ({}));
            await handler(makeEvent(), { awsRequestId: "req-js-001" });

            for (const detail of [
                ...detailsOf("NodeRunStarted"),
                ...detailsOf("NodeRunCompleted"),
            ]) {
                assert.equal(detail.log_group, "/aws/lambda/ml2-dev-pipe-js-node");
                assert.equal(detail.log_stream, "2026/07/28/[$LATEST]abcdef");
                assert.equal(detail.lambda_request_id, "req-js-001");
            }
        } finally {
            if (priorGroup === undefined) delete process.env.AWS_LAMBDA_LOG_GROUP_NAME;
            else process.env.AWS_LAMBDA_LOG_GROUP_NAME = priorGroup;
            if (priorStream === undefined) delete process.env.AWS_LAMBDA_LOG_STREAM_NAME;
            else process.env.AWS_LAMBDA_LOG_STREAM_NAME = priorStream;
        }
    });

    it("a runtime with no log location emits events without the fields", async () => {
        const priorGroup = process.env.AWS_LAMBDA_LOG_GROUP_NAME;
        delete process.env.AWS_LAMBDA_LOG_GROUP_NAME;
        try {
            const handler = nodeHandler(async () => ({}));
            await handler(makeEvent());

            const [started] = detailsOf("NodeRunStarted");
            assert.ok(!("log_group" in started));
        } finally {
            if (priorGroup !== undefined) process.env.AWS_LAMBDA_LOG_GROUP_NAME = priorGroup;
        }
    });
});

// ---------------------------------------------------------------------------
// 2. Best-effort semantics
// ---------------------------------------------------------------------------

describe("nodeHandler — event publishing is best-effort", () => {
    it("a throwing transport never breaks the handler response", async () => {
        setEventTransport(async () => {
            throw new Error("EventBridge is down");
        });

        const handler = nodeHandler(async () => ({ data: { ok: true } }));
        const response = await handler(makeEvent());

        assert.equal(response.status, "completed");
    });

    it("no bus configured → no emission, handler unaffected", async () => {
        delete process.env.EVENT_BUS_NAME;

        const handler = nodeHandler(async () => ({ data: { ok: true } }));
        const response = await handler(makeEvent());

        assert.equal(response.status, "completed");
        assert.equal(captured.length, 0);
    });
});

// ---------------------------------------------------------------------------
// 3. Schema conformance — same schemas as Python (one contract, two runtimes)
// ---------------------------------------------------------------------------

function loadValidator() {
    // ajv 8 (Ajv2020 — one draft per instance) is installed for the contracts
    // conformance suite; reuse it when present. Otherwise fall back to
    // required-field checks (CI always runs the full ajv validation).
    try {
        const require = createRequire(join(CONTRACTS_DIR, "package.json"));
        const { Ajv2020 } = require("ajv/dist/2020.js");
        const addFormats = require("ajv-formats");
        const ajv = new Ajv2020({ strict: false, allErrors: true });
        addFormats.default ? addFormats.default(ajv) : addFormats(ajv);
        // Every shared-definitions file (common, provenance, ...).
        for (const file of readdirSync(EVENTS_DIR).filter((f) => f.endsWith(".defs.schema.json"))) {
            ajv.addSchema(JSON.parse(readFileSync(join(EVENTS_DIR, file), "utf-8")));
        }
        return {
            validate(schemaFile, envelope) {
                const schema = JSON.parse(readFileSync(join(EVENTS_DIR, schemaFile), "utf-8"));
                const validateFn = ajv.getSchema(schema.$id) ?? ajv.compile(schema);
                const ok = validateFn(envelope);
                return { ok, errors: validateFn.errors };
            },
        };
    } catch {
        return null;
    }
}

describe("JS emissions validate against contracts/events schemas", () => {
    const cases = [
        {
            detailType: "NodeRunStarted",
            schemaFile: "node-run-started.schema.json",
            run: async () => nodeHandler(async () => ({}))(makeEvent()),
        },
        {
            detailType: "NodeRunCompleted",
            schemaFile: "node-run-completed.schema.json",
            run: async () =>
                nodeHandler(async () => ({
                    thumbnail: { assetId: "asset-1", representationId: "rep-1" },
                }))(makeEvent()),
        },
        {
            detailType: "NodeRunCompleted",
            schemaFile: "node-run-completed.schema.json",
            name: "NodeRunCompleted (failed path)",
            run: async () => {
                // The wrapper rethrows class-named; the event is
                // emitted before the throw.
                await assert.rejects(() =>
                    nodeHandler(async () => {
                        throw new NodePermanentError("x");
                    })(makeEvent()),
                );
            },
        },
    ];

    for (const { detailType, schemaFile, run, name } of cases) {
        it(`${name ?? detailType} emission validates against ${schemaFile}`, async (t) => {
            if (!existsSync(join(EVENTS_DIR, schemaFile))) {
                t.skip(`contracts/events/${schemaFile} not present — CI conformance covers this`);
                return;
            }
            await run();
            const entries = eventsOf(detailType);
            assert.ok(entries.length >= 1, `expected a ${detailType} emission`);
            const entry = entries[entries.length - 1];

            // Envelope shape the schema validates: {detail-type, source, detail}
            const envelope = {
                "detail-type": entry.detailType,
                source: entry.source,
                detail: entry.detail,
            };

            const validator = loadValidator();
            if (validator) {
                const { ok, errors } = validator.validate(schemaFile, envelope);
                assert.ok(
                    ok,
                    `${detailType} emission failed schema validation:\n` +
                        JSON.stringify(errors, null, 2) +
                        "\nemission:\n" +
                        JSON.stringify(envelope, null, 2),
                );
            } else {
                // Fallback: assert every schema-required field is present.
                const schema = JSON.parse(readFileSync(join(EVENTS_DIR, schemaFile), "utf-8"));
                for (const field of schema.properties.detail.required ?? []) {
                    assert.ok(
                        field in entry.detail,
                        `${detailType} emission missing schema-required detail field '${field}'`,
                    );
                }
            }
        });
    }
});
