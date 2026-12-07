/**
 * Step replay in the JS middleware — the port of Python's `replay.py`.
 *
 * The step identity keys a DynamoDB pointer BOTH runtimes read and write, so a
 * byte difference between them would make JS reuse the wrong output or never
 * reuse at all. The golden vectors in contracts/replay/step-identity-vectors.json
 * are generated from the Python implementation; this suite (and Python's) must
 * reproduce every one exactly.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test replay.test.mjs
 */

import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { installHarness, makeEvent, uriFor, INSTANCE_ID, EXEC_PREFIX, DATA_BUCKET } from "./harness.mjs";

const { nodeHandler } = await import("./index.ts");
const replay = await import("./replay.ts");

const VECTORS = JSON.parse(
    readFileSync(fileURLToPath(new URL("../../../../contracts/replay/step-identity-vectors.json", import.meta.url)), "utf8"),
);

let h;
let savedEnv;
beforeEach(() => {
    h = installHarness();
    savedEnv = process.env.ENVIRONMENT;
    process.env.ENVIRONMENT = "dev";
});
afterEach(() => {
    h.restore();
    replay.setReplayTable(undefined);
    if (savedEnv === undefined) delete process.env.ENVIRONMENT;
    else process.env.ENVIRONMENT = savedEnv;
});

describe("golden step identities (generated from Python)", () => {
    assert.ok(VECTORS.vectors.length >= 8);
    for (const v of VECTORS.vectors) {
        it(v.name, () => {
            process.env.ENVIRONMENT = v.environment;
            const identity = replay.buildStepIdentity({
                ctx: { ...v.ctx, config: v.config, secret_redactions: v.secret_redactions, subject_inputs: v.subject_inputs ?? [] },
                replayBlock: v.replay,
                inputsData: v.inputs,
                extraInputs: v.extra_inputs,
                // Python's subject field names → the JS ResolvedSubject's.
                subject: v.subject ? { assetId: v.subject.asset_id, contentHash: v.subject.content_hash } : null,
            });
            if (v.expected === null) {
                assert.equal(identity, null);
                return;
            }
            assert.equal(identity.resolvedConfigDigest, v.expected.resolvedConfigDigest);
            assert.equal(identity.inputChecksum, v.expected.inputChecksum);
            assert.equal(identity.declaredInputSetDigest, v.expected.declaredInputSetDigest);
            assert.equal(replay.computeStepReplayKey(identity), v.expected.stepReplayKey);
        });
    }

    it("refuses to build an identity without ENVIRONMENT", () => {
        delete process.env.ENVIRONMENT;
        const v = VECTORS.vectors[0];
        assert.throws(
            () => replay.buildStepIdentity({ ctx: { ...v.ctx, config: {}, secret_redactions: {} }, replayBlock: v.replay, inputsData: v.inputs }),
            /ENVIRONMENT environment variable is required/,
        );
    });
});

/** An in-memory replay pointer table. */
function memoryTable() {
    const items = new Map();
    const updates = [];
    return {
        items,
        updates,
        async getItem(key) {
            return items.get(`${key.PK}|${key.SK}`);
        },
        async updateItem(params) {
            updates.push(params);
            const k = `${params.Key.PK}|${params.Key.SK}`;
            const existing = items.get(k);
            const c = params.ExpressionAttributeValues[":c"];
            if (existing?.latestCompletedAt && !(existing.latestCompletedAt < c)) {
                throw Object.assign(new Error("conditional"), { name: "ConditionalCheckFailedException" });
            }
            items.set(k, {
                latestCompletedAt: c,
                latestSuccessfulStepManifestUri: params.ExpressionAttributeValues[":u"],
                latestSuccessfulExecutionId: params.ExpressionAttributeValues[":e"],
                node_run_id: params.ExpressionAttributeValues[":nr"],
                status: "SUCCEEDED",
                invalidated: false,
            });
        },
    };
}

const REPLAY = { allow_reuse: true, code_package_digest: "sha256:" + "a".repeat(64) };
const INPUT = { data: { asset_id: "asset-1", asset_checksum: "CRC64NVME:AbC123==" } };

function seedInput() {
    h.s3.seed(uriFor(`nodes/${INSTANCE_ID}/input.json`), { ...INPUT, source_instance_id: "trigger", artifacts: {} });
}

describe("replay through the wrapper", () => {
    it("a miss executes, writes the step manifest, and advances the pointer", async () => {
        const table = memoryTable();
        replay.setReplayTable(table);
        seedInput();
        let ran = 0;
        const result = await nodeHandler(async () => {
            ran += 1;
            return { width: 256 };
        })(makeEvent({}, { replay: REPLAY }));
        assert.equal(ran, 1);
        assert.equal(result.status, "completed");
        const manifestUri = `s3://${DATA_BUCKET}/${EXEC_PREFIX}steps/${INSTANCE_ID}/step-manifest.json`;
        const manifest = h.written()[manifestUri].value;
        assert.equal(manifest.status, "SUCCEEDED");
        assert.deepEqual(manifest.data, { width: 256 });
        assert.equal(table.updates.length, 1);
        assert.equal(h.detailOf("NodeRunCompleted").document_uris.step_manifest, manifestUri);
    });

    it("a hit skips the handler and attaches the original output by reference", async () => {
        const table = memoryTable();
        replay.setReplayTable(table);
        seedInput();
        // First run populates the pointer and its manifest.
        await nodeHandler(async () => new (await import("./index.ts")).NodeOutput({
            data: { width: 256 },
            artifacts: { thumb: "s3://derived/thumb.webp" },
        }))(makeEvent({}, { replay: REPLAY }));
        let ran = 0;
        const result = await nodeHandler(async () => {
            ran += 1;
            return {};
        })(makeEvent({ execution_id: "exec-2", execution_prefix: EXEC_PREFIX }, { replay: REPLAY }));
        assert.equal(ran, 0, "handler must not run on a hit");
        assert.equal(result.status, "reused");
        assert.equal(result.reused, true);
        const output = h.written()[result.payload_uri].value;
        assert.equal(output.reused, true);
        assert.deepEqual(output.artifacts, { thumb: "s3://derived/thumb.webp" });
        assert.deepEqual(output.data, { width: 256 });
        const completed = h.detailsOf("NodeRunCompleted").at(-1);
        assert.equal(completed.reused, true);
        assert.equal(completed.replay_decision, "STEP_REUSED");
        assert.equal(completed.side_effects_suppression_recommended, true);
        assert.ok(completed.reused_from_step_manifest_uri);
    });

    it("an invalidated pointer or a dangling manifest is a miss", async () => {
        const table = memoryTable();
        replay.setReplayTable(table);
        seedInput();
        await nodeHandler(async () => ({ a: 1 }))(makeEvent({}, { replay: REPLAY }));
        for (const item of table.items.values()) item.invalidated = true;
        let ran = 0;
        await nodeHandler(async () => {
            ran += 1;
            return {};
        })(makeEvent({}, { replay: REPLAY }));
        assert.equal(ran, 1);
        for (const item of table.items.values()) {
            item.invalidated = false;
            item.latestSuccessfulStepManifestUri = uriFor("steps/nope/step-manifest.json");
        }
        await nodeHandler(async () => {
            ran += 1;
            return {};
        })(makeEvent({}, { replay: REPLAY }));
        assert.equal(ran, 2);
    });

    it("a failed run writes a FAILED manifest and never advances the pointer", async () => {
        const table = memoryTable();
        replay.setReplayTable(table);
        seedInput();
        await assert.rejects(
            nodeHandler(async () => {
                throw new Error("boom");
            })(makeEvent({}, { replay: REPLAY })),
        );
        const manifest = h.written()[`s3://${DATA_BUCKET}/${EXEC_PREFIX}steps/${INSTANCE_ID}/step-manifest.json`].value;
        assert.equal(manifest.status, "FAILED");
        assert.ok(manifest.errorUri.endsWith("error.json"));
        assert.equal(table.updates.length, 0);
    });

    it("fails open: a broken table means execute", async () => {
        replay.setReplayTable({
            async getItem() {
                throw new Error("ddb down");
            },
            async updateItem() {
                throw new Error("ddb down");
            },
        });
        seedInput();
        let ran = 0;
        const result = await nodeHandler(async () => {
            ran += 1;
            return {};
        })(makeEvent({}, { replay: REPLAY }));
        assert.equal(ran, 1);
        assert.equal(result.status, "completed");
    });

    it("no replay block (allow_reuse false) is plain execution", async () => {
        const table = memoryTable();
        replay.setReplayTable(table);
        seedInput();
        await nodeHandler(async () => ({}))(makeEvent());
        assert.equal(table.updates.length, 0);
        assert.equal(h.written()[`s3://${DATA_BUCKET}/${EXEC_PREFIX}steps/${INSTANCE_ID}/step-manifest.json`], undefined);
    });

    it("the pointer only moves forward", async () => {
        const table = memoryTable();
        const identity = replay.buildStepIdentity({
            ctx: { tenant_id: "t", instance_id: "n", node_id: "x", version: "1", config: {}, secret_redactions: {} },
            replayBlock: REPLAY,
            inputsData: INPUT.data,
        });
        replay.setReplayTable(table);
        const ctx = { pipeline_id: "p", node_run_id: "r", execution_id: "e" };
        assert.equal(await replay.advanceReplayPointer({ identity, ctx, manifestUri: "s3://b/2", completedAt: "2026-01-02" }), true);
        assert.equal(await replay.advanceReplayPointer({ identity, ctx, manifestUri: "s3://b/1", completedAt: "2026-01-01" }), false);
        assert.equal([...table.items.values()][0].latestSuccessfulStepManifestUri, "s3://b/2");
    });
});

describe("replay fails open when the reuse cannot be recorded", () => {
    it("a failed output.json write on a hit executes the handler instead", async () => {
        const table = memoryTable();
        replay.setReplayTable(table);
        seedInput();
        await nodeHandler(async () => ({ width: 256 }))(makeEvent({}, { replay: REPLAY }));
        const realPut = h.s3.putObject;
        // Every attempt (S3Helpers retries) to write the REUSED envelope fails;
        // the executed run's own output.json still lands.
        h.s3.putObject = async (params) => {
            const body = new TextDecoder().decode(params.body);
            if (params.key.endsWith(`nodes/${INSTANCE_ID}/output.json`) && body.includes('"reused":true')) {
                throw Object.assign(new Error("denied"), { name: "AccessDenied" });
            }
            return realPut(params);
        };
        let ran = 0;
        const result = await nodeHandler(async () => {
            ran += 1;
            return { width: 512 };
        })(makeEvent({}, { replay: REPLAY }));
        assert.equal(ran, 1);
        assert.equal(result.status, "completed");
    });
});

// ---------------------------------------------------------------------------
// The subject anchors the identity (the protocol pipelines actually run on)
// ---------------------------------------------------------------------------

/** Asset Service stub on fetch: the subject's original resolves with a content hash. */
function stubOriginal(contentHash = "txAozkWpcmk=") {
    const calls = [];
    const original = globalThis.fetch;
    globalThis.fetch = async (url, init) => {
        calls.push({ url: String(url), body: init?.body ? JSON.parse(init.body) : undefined });
        return new Response(
            JSON.stringify({
                data: {
                    representationId: "rep-src",
                    purpose: "source/original",
                    structure: "single_file",
                    primaryComponentId: "c1",
                    components: [{ component_id: "c1", role: "media", location: { uri: "s3://ingest/a.jpg" } }],
                    contentHash,
                },
            }),
            { status: 200 },
        );
    };
    return { calls, restore: () => (globalThis.fetch = original) };
}

describe("replay anchored on the run's subject", () => {
    let savedUrl;
    beforeEach(() => {
        savedUrl = process.env.ASSET_SERVICE_URL;
        process.env.ASSET_SERVICE_URL = "https://assets.example";
    });
    afterEach(() => {
        if (savedUrl === undefined) delete process.env.ASSET_SERVICE_URL;
        else process.env.ASSET_SERVICE_URL = savedUrl;
    });

    const envelope = { schema: "trigger-output/2", assetId: "a-subject" };
    const run = async (table, data, execId) => {
        replay.setReplayTable(table);
        h.s3.seed(uriFor(`nodes/${INSTANCE_ID}/input.json`), { data, source_instance_id: "trigger", artifacts: {} });
        let ran = 0;
        const result = await nodeHandler(async () => {
            ran += 1;
            return { windows: [1, 2, 3] };
        })(makeEvent({ execution_id: execId, subject_assets: [{ assetId: "a-subject" }] }, { replay: REPLAY }));
        return { result, ran };
    };

    it("a node with no consumes is anchored on its subject's original; the second run is reused", async () => {
        const assets = stubOriginal();
        try {
            const table = memoryTable();
            const first = await run(table, envelope, "exec-1");
            assert.deepEqual([first.result.status, first.ran], ["completed", 1]);
            assert.equal(table.updates.length, 1);
            assert.equal(table.updates[0].Key.PK.endsWith("#ASSET#a-subject"), true);
            assert.equal(table.updates[0].ExpressionAttributeValues[":chk"], "contentHash:txAozkWpcmk=");
            assert.deepEqual(assets.calls[0].body.accepts, ["source/original"]);

            const second = await run(table, envelope, "exec-2");
            assert.deepEqual([second.result.status, second.ran], ["reused", 0]);
        } finally {
            assets.restore();
        }
    });

    it("different upstream data on the same subject is a different step", async () => {
        const assets = stubOriginal();
        try {
            const table = memoryTable();
            await run(table, { duration_seconds: 60 }, "exec-1");
            const second = await run(table, { duration_seconds: 90 }, "exec-2");
            assert.deepEqual([second.result.status, second.ran], ["completed", 1]);
            assert.equal(table.items.size, 2);
        } finally {
            assets.restore();
        }
    });

    it("an unreachable table executes and warns (no longer a debug-only miss)", async () => {
        const assets = stubOriginal();
        const cap = [];
        const saved = process.stdout.write;
        process.stdout.write = function (chunk, ...rest) {
            cap.push(String(chunk));
            return saved.call(process.stdout, chunk, ...rest);
        };
        try {
            const broken = {
                async getItem() {
                    throw Object.assign(new Error("Requested resource not found"), { name: "ResourceNotFoundException" });
                },
                async updateItem() {},
            };
            const { result, ran } = await run(broken, envelope, "exec-1");
            assert.deepEqual([result.status, ran], ["completed", 1]);
        } finally {
            process.stdout.write = saved;
            assets.restore();
        }
        const warnings = cap.filter((l) => l.includes('"level":"WARN') && l.includes("Step replay lookup failed"));
        assert.equal(warnings.length, 1, "expected one WARN line naming the failed lookup");
    });
});
