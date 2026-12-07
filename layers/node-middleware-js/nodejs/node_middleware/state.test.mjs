/**
 * `ctx.state` in the JS middleware — the port of Python's `medialake_node_core/state.py`.
 *
 * Keys are checked against contracts/pipeline-state/key-vectors.json (generated from
 * the backend key module, asserted by Python too). Operations run against an
 * in-memory `StateTable` with DynamoDB's conditional-write semantics.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test state.test.mjs
 */

import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { installHarness, makeEvent } from "./harness.mjs";

const state = await import("./state.ts");
const { nodeHandler } = await import("./index.ts");
const { runAsHandler, HandlerAbandonedError } = await import("./run_context.ts");
const { classifyError } = await import("./errors.ts");

const VECTORS = JSON.parse(
    readFileSync(fileURLToPath(new URL("../../../../contracts/pipeline-state/key-vectors.json", import.meta.url)), "utf8"),
);

const TENANT = "tenant-a";
const PIPELINE = "pipe-1";
const BUCKET = "mlake-dev-pipeline-data";

function block(over = {}) {
    return {
        table: "mlake-dev-pipeline-trigger-state",
        tenant_id: TENANT,
        pipeline_id: PIPELINE,
        partitions: 8,
        grouped: true,
        ns: "e1",
        scopes: {
            pipeline: { ttl_days: 30, max_bytes: 4 * 1024 * 1024 },
            step: { ttl_days: 30, max_bytes: 4 * 1024 * 1024 },
            execution: { ttl_days: 2, max_bytes: 1024 * 1024 },
        },
        slots: {
            hour: { name: "hour", access: "read_write", sensitive: false },
            names: { name: "names-doc", access: "read", sensitive: false },
            counts: { name: "counts", access: "read_write", sensitive: false },
        },
        step: { access: "read_write", schema_version: 1, sensitive: true },
        execution: { access: "read_write" },
        trigger: { access: "read" },
        overflow_bucket: BUCKET,
        overflow_prefix: `pipeline-state/${TENANT}/${PIPELINE}/`,
        ...over,
    };
}

/** An in-memory StateTable with DynamoDB's conditional-write semantics. */
class FakeTable {
    constructor() {
        this.rows = new Map();
    }
    k(key) {
        return `${key.PK}|${key.SK}`;
    }
    check(current, c) {
        if (c.mustNotExist) {
            if (current) throw new state.ConditionFailed(structuredClone(current));
            return;
        }
        if (!current || Number(current.revision) !== c.revision) {
            throw new state.ConditionFailed(current ? structuredClone(current) : undefined);
        }
        if (c.docOnly && current.kind !== undefined && current.kind !== "doc") {
            throw new state.ConditionFailed(structuredClone(current));
        }
    }
    async get(key) {
        const row = this.rows.get(this.k(key));
        return row ? structuredClone(row) : undefined;
    }
    async put(item, c) {
        const current = this.rows.get(this.k(item));
        this.check(current, c);
        this.rows.set(this.k(item), structuredClone(item));
        return current ? structuredClone(current) : undefined;
    }
    async remove(key, c) {
        const current = this.rows.get(this.k(key));
        if (c.mustNotExist) {
            if (current) throw new state.ConditionFailed(structuredClone(current));
            return undefined;
        }
        this.check(current, c);
        this.rows.delete(this.k(key));
        return structuredClone(current);
    }
    async addCounter(key, field, by, attributes) {
        const current = this.rows.get(this.k(key));
        if (current && current.kind !== undefined && current.kind !== "counter") {
            throw new state.ConditionFailed(structuredClone(current));
        }
        const row = { ...(current ?? {}), ...key, ...attributes, kind: "counter" };
        row.created_at = current?.created_at ?? attributes.updated_at;
        row[`cnt_${field}`] = Number(current?.[`cnt_${field}`] ?? 0) + by;
        row.revision = Number(current?.revision ?? 0) + 1;
        this.rows.set(this.k(key), row);
        return structuredClone(row);
    }
    async query({ pk, beginsWith, between, limit, startKey }) {
        let items = [...this.rows.values()]
            .filter((r) => r.PK === pk)
            .filter((r) => (beginsWith !== undefined ? r.SK.startsWith(beginsWith) : true))
            .filter((r) => (between ? r.SK >= between[0] && r.SK <= between[1] : true))
            .sort((a, b) => (a.SK < b.SK ? -1 : a.SK > b.SK ? 1 : 0));
        if (startKey) items = items.filter((r) => r.SK > startKey.SK);
        const page = limit ? items.slice(0, limit) : items;
        const more = limit && items.length > limit;
        return {
            items: page.map((r) => structuredClone(r)),
            lastKey: more ? { PK: pk, SK: page[page.length - 1].SK } : undefined,
        };
    }
}

class FakeObjects {
    constructor() {
        this.objects = new Map();
        this.failures = [];
    }
    async get(bucket, key) {
        const failure = this.failures.shift();
        if (failure) {
            const err = new Error(failure);
            err.name = failure;
            throw err;
        }
        const body = this.objects.get(`${bucket}/${key}`);
        if (!body) {
            const err = new Error("NoSuchKey");
            err.name = "NoSuchKey";
            throw err;
        }
        return body;
    }
    async put(bucket, key, body) {
        this.objects.set(`${bucket}/${key}`, Uint8Array.from(body));
    }
    async remove(bucket, key) {
        this.objects.delete(`${bucket}/${key}`);
    }
}

let table;
let objects;

function store(opts = {}) {
    return new state.StateStore("block" in opts ? opts.block : block(), {
        runGroup: opts.group ?? "01a1d51f5cab_9b7c045a44bd",
        ctxTenantId: opts.tenant ?? TENANT,
        executionId: "exec-1",
        instanceId: "n_advance",
        nodeId: "live-hour-advance-prepare",
        version: "1.0.0",
        nodeRunId: opts.nodeRunId ?? "nr-1",
        subjectAssetIds: ["01a1d51f5cab_9b7c045a44bd"],
        triggerInstanceIds: ["n_trigger1"],
    });
}

beforeEach(() => {
    table = new FakeTable();
    objects = new FakeObjects();
    state.setStateTable(table);
    state.setStateObjects(objects);
});
afterEach(() => {
    state.setStateTable(undefined);
    state.setStateObjects(undefined);
});

describe("state keys", () => {
    it("match every shared vector", () => {
        for (const v of VECTORS.vectors) {
            const gk = v.scope === "execution" ? "" : state.encodeGroup(v.group);
            const key = state.stateKey({
                tenantId: v.tenant_id,
                pipelineId: v.pipeline_id,
                partitions: v.partitions,
                scope: v.scope,
                ns: v.ns,
                gk: gk || "_",
                instanceId: v.instance_id,
                executionId: v.execution_id,
                name: v.name,
            });
            assert.equal(gk, v.expected.gk, `gk of ${JSON.stringify(v.group)}`);
            assert.deepEqual(key, { PK: v.expected.PK, SK: v.expected.SK });
            assert.equal(
                state.overflowKey(v.tenant_id, v.pipeline_id, v.scope, key.SK, v.revision, v.nonce),
                v.expected.overflow_key,
            );
        }
        const t = VECTORS.trigger;
        assert.equal(`TS#${t.trigger_instance_id}#${t.asset_id}`, t.expected.SK);
    });
});

describe("state operations", () => {
    it("put, get, delete round trip with revisions", async () => {
        const s = store();
        const scope = s.pipeline();
        assert.equal(await scope.get("hour"), null);
        assert.equal((await scope.put("hour", { segments: [1, 2] }, { expectedRevision: 0 })).revision, 1);
        const doc = await scope.get("hour");
        assert.deepEqual(doc.value, { segments: [1, 2] });
        assert.equal(doc.writer.node_run_id, "nr-1");
        await assert.rejects(scope.put("hour", {}, { expectedRevision: 0 }), (e) => e.name === "StateRevisionConflict" && e.found === 1);
        await scope.delete("hour", { expectedRevision: 1 });
        assert.equal(await scope.get("hour"), null);
        await scope.delete("hour", { expectedRevision: 0 });
        assert.deepEqual(s.writes.map((w) => w.revision), [1, 0, 0]);
    });

    it("refuses writes to read slots and undeclared slots", async () => {
        const scope = store().pipeline();
        await assert.rejects(scope.put("names", {}, { expectedRevision: 0 }), { name: "StateAccessDenied" });
        await assert.rejects(scope.get("nope"), { name: "StateAccessDenied" });
    });

    it("update re-applies on conflict, and NO_CHANGE / DELETE", async () => {
        const scope = store().pipeline();
        await scope.put("hour", { n: 1 }, { expectedRevision: 0 });
        let calls = 0;
        const doc = await scope.update("hour", (value) => {
            calls += 1;
            if (calls === 1) {
                // A concurrent writer between our read and our write.
                table.rows.forEach((row) => {
                    row.revision = 2;
                    row.doc = JSON.stringify({ n: 10 });
                });
            }
            return { n: value.n + 1 };
        });
        assert.deepEqual(doc.value, { n: 11 });
        assert.equal((await scope.update("hour", () => state.NO_CHANGE)).revision, 3);
        assert.equal(await scope.update("hour", () => state.DELETE), null);
    });

    it("update gives up after its attempts", async () => {
        const scope = store().pipeline();
        await scope.put("hour", { n: 1 }, { expectedRevision: 0 });
        scope.put = async () => {
            throw new state.StateRevisionConflict("pipeline", "hour", 1, 2);
        };
        await assert.rejects(scope.update("hour", () => ({ n: 2 }), { maxAttempts: 3 }), { name: "StateConflictExhausted" });
    });

    it("counters never conflict and kinds do not mix", async () => {
        const scope = store().pipeline();
        assert.equal(await scope.increment("counts", "windows"), 1);
        assert.equal(await scope.increment("counts", "windows", { by: 4 }), 5);
        const doc = await scope.get("counts");
        assert.equal(doc.kind, "counter");
        assert.deepEqual(doc.value, { windows: 5 });
        await assert.rejects(scope.put("counts", { x: 1 }, { expectedRevision: 2 }), { name: "StateKindMismatch" });
        await scope.put("hour", { x: 1 }, { expectedRevision: 0 });
        await assert.rejects(scope.increment("hour", "x"), { name: "StateKindMismatch" });
    });

    it("lists documents and pages groups without splitting one", async () => {
        for (const g of ["g0", "g1", "g2"]) {
            await store({ group: g }).pipeline().put("hour", { g }, { expectedRevision: 0 });
        }
        const s = store({ group: "g0" });
        const { entries } = await s.pipeline().list();
        assert.deepEqual(entries.map((e) => e.name), ["hour"]);
        const seen = [];
        let cursor = null;
        do {
            const page = await s.pipelineGroups({ limit: 1, cursor });
            seen.push(...page.groups.map((g) => g.gk));
            cursor = page.cursor;
        } while (cursor);
        assert.deepEqual(seen.sort(), ["g0", "g1", "g2"]);
    });

    it("step state is per group; execution state has no group", async () => {
        const s = store();
        await s.step().put("carry", { tail: 3 }, { expectedRevision: 0 });
        await s.execution().put("found", { n: 1 }, { expectedRevision: 0 });
        const other = store({ group: "other" });
        assert.equal(await other.step().get("carry"), null);
        assert.deepEqual((await other.execution().get("found")).value, { n: 1 });
    });

    it("a step row of another schema version reads absent and its revision continues", async () => {
        await store().step().put("carry", { v: 1 }, { expectedRevision: 0 });
        const newer = store({ block: block({ step: { access: "read_write", schema_version: 2 } }) }).step();
        assert.equal(await newer.get("carry"), null);
        assert.equal((await newer.put("carry", { v: 2 }, { expectedRevision: 0 })).revision, 2);
    });

    it("an expired row reads absent", async () => {
        const scope = store().pipeline();
        await scope.put("hour", { old: true }, { expectedRevision: 0 });
        table.rows.forEach((row) => {
            row.ttl = Math.floor(Date.now() / 1000) - 10;
        });
        assert.equal(await scope.get("hour"), null);
        assert.equal((await scope.put("hour", { new: true }, { expectedRevision: 0 })).revision, 2);
    });
});

describe("state refusals", () => {
    it("not enabled, tenant mismatch, undeclared scopes", () => {
        assert.throws(() => store({ block: {} }).pipeline(), { name: "StateNotEnabled" });
        assert.throws(() => store({ tenant: "tenant-b" }).pipeline(), { name: "StateAccessDenied" });
        assert.throws(() => store({ block: block({ execution: undefined }) }).execution(), { name: "StateAccessDenied" });
        assert.throws(() => store({ block: block({ trigger: undefined }) }).trigger(), { name: "StateAccessDenied" });
    });

    it("a groupless start needs an explicit group", async () => {
        const s = store({ group: "" });
        assert.throws(() => s.pipeline(), { name: "StateGroupRequired" });
        await s.pipeline({ group: "hour-asset" }).put("hour", { a: 1 }, { expectedRevision: 0 });
        await store({ group: "", block: block({ grouped: false }) }).pipeline().put("hour", { shared: 1 }, { expectedRevision: 0 });
    });

    it("too large", async () => {
        const scope = store({ block: block({ scopes: { pipeline: { ttl_days: 1, max_bytes: 1024 } } }) }).pipeline();
        await assert.rejects(scope.put("hour", { x: "y".repeat(2000) }, { expectedRevision: 0 }), { name: "StateTooLarge" });
    });

    it("writes after the timeout guard fired are refused", async () => {
        const controller = new AbortController();
        controller.abort();
        const scope = store().pipeline();
        await runAsHandler(controller.signal, async () => {
            await assert.rejects(scope.put("hour", {}, { expectedRevision: 0 }), HandlerAbandonedError);
        });
    });

    it("errors classify as the contract says", () => {
        const cases = [
            [new state.StateRevisionConflict("p", "h", 1, 2), "NodeTransientError"],
            [new state.StateConflictExhausted("x"), "NodeThrottledError"],
            [new state.StateAccessDenied("x"), "NodeContractError"],
            [new state.StateGroupRequired("x"), "NodeContractError"],
            [new state.StateNotEnabled("x"), "NodeContractError"],
            [new state.StateKindMismatch("x"), "NodeContractError"],
            [new state.StateTooLarge("x"), "NodePermanentError"],
            [new state.StateUnavailable("x"), "NodeTransientError"],
        ];
        for (const [err, expected] of cases) {
            const result = classifyError(err);
            assert.equal(result.errorClass, expected, err.name);
            assert.equal(result.classified, true, err.name);
        }
    });
});

describe("state overflow", () => {
    const big = (n = 140_000) => ({ blob: "z".repeat(n) });

    it("round trips through S3 and deletes the replaced body", async () => {
        const scope = store().pipeline();
        await scope.put("hour", big(), { expectedRevision: 0 });
        const [row] = [...table.rows.values()];
        assert.ok(row.overflow_uri.startsWith(`s3://${BUCKET}/pipeline-state/`));
        assert.equal(row.doc, undefined);
        assert.deepEqual((await scope.get("hour")).value, big());
        await scope.put("hour", big(150_000), { expectedRevision: 1 });
        assert.equal(objects.objects.size, 1);
        assert.ok([...objects.objects.keys()][0].includes("/2-"));
    });

    it("the loser of a race deletes its own body", async () => {
        await store().pipeline().put("hour", big(), { expectedRevision: 0 });
        await assert.rejects(store({ nodeRunId: "nr-loser" }).pipeline().put("hour", big(), { expectedRevision: 0 }), {
            name: "StateRevisionConflict",
        });
        assert.equal(objects.objects.size, 1);
        assert.ok(![...objects.objects.keys()][0].includes("nr-loser"));
    });

    for (const code of ["NoSuchKey", "AccessDenied"]) {
        it(`re-reads once after ${code}`, async () => {
            const scope = store().pipeline();
            await scope.put("hour", big(), { expectedRevision: 0 });
            objects.failures.push(code);
            assert.deepEqual((await scope.get("hour")).value, big());
        });
    }

    it("a body missing twice is unavailable; denied twice is permanent", async () => {
        const scope = store().pipeline();
        await scope.put("hour", big(), { expectedRevision: 0 });
        objects.failures.push("NoSuchKey", "NoSuchKey");
        await assert.rejects(scope.get("hour"), { name: "StateUnavailable" });
        objects.failures.push("AccessDenied", "AccessDenied");
        await assert.rejects(scope.get("hour"), { name: "NodePermanentError" });
    });

    for (const [code, counted] of [
        ["ProvisionedThroughputExceededException", 1],
        ["ThrottlingException", 1],
        ["RequestLimitExceeded", 1],
        ["InternalServerError", 0],
    ]) {
        it(`${code} is unavailable and counts ${counted} as PipelineStateThrottled`, async () => {
            const s = store();
            table.get = async () => {
                const err = new Error(code);
                err.name = code;
                throw err;
            };
            await assert.rejects(s.pipeline().get("hour"), { name: "StateUnavailable" });
            assert.equal(s.counters.PipelineStateThrottled ?? 0, counted);
        });
    }

    it("a checksum mismatch is unavailable", async () => {
        const scope = store().pipeline();
        await scope.put("hour", big(), { expectedRevision: 0 });
        const [k] = [...objects.objects.keys()];
        objects.objects.set(k, new TextEncoder().encode('{"tampered":true}'));
        await assert.rejects(scope.get("hour"), { name: "StateUnavailable" });
        const [row] = [...table.rows.values()];
        assert.notEqual(row.doc_sha256, createHash("sha256").update('{"tampered":true}').digest("hex"));
    });
});

describe("state — interleaved commutative updates all apply", () => {
    // A seeded generator instead of fast-check (not a layer dependency): each trial
    // nests writer i+1's whole update between writer i's read and its write.
    function rng(seed) {
        let x = seed >>> 0 || 1;
        return () => {
            x ^= x << 13;
            x ^= x >>> 17;
            x ^= x << 5;
            return (x >>> 0) / 2 ** 32;
        };
    }
    for (let trial = 1; trial <= 15; trial += 1) {
        it(`trial ${trial}`, async () => {
            table = new FakeTable();
            state.setStateTable(table);
            const random = rng(trial * 7919);
            const increments = Array.from({ length: 2 + Math.floor(random() * 5) }, () => 1 + Math.floor(random() * 50));
            const stores = increments.map((_, i) => store({ nodeRunId: `nr-${i}` }));
            async function run(i) {
                let first = true;
                await stores[i].pipeline().update(
                    "hour",
                    (value) => {
                        if (first && i + 1 < stores.length) {
                            first = false;
                            pending.push(run(i + 1));
                        }
                        return { n: (value?.n ?? 0) + increments[i] };
                    },
                    { maxAttempts: 20 },
                );
            }
            const pending = [];
            await run(0);
            while (pending.length) await pending.shift();
            const final = await store().pipeline().get("hour");
            assert.equal(final.value.n, increments.reduce((a, b) => a + b, 0));
        });
    }
});

describe("ctx.state on the handler", () => {
    let h;
    beforeEach(() => {
        h = installHarness();
    });
    afterEach(() => {
        h.restore();
    });

    it("a node with a state block reports its writes on NodeRunCompleted", async () => {
        const handler = nodeHandler(async (ctx) => {
            await ctx.state.pipeline().put("hour", { a: 1 }, { expectedRevision: 0 });
            return {};
        });
        await handler(makeEvent({ state: block(), state_group: "g-1" }));
        const detail = h.detailOf("NodeRunCompleted");
        assert.deepEqual(detail.state_writes, [
            { scope: "pipeline", name: "hour", group: "g-1", revision: 1, size_bytes: 7, overflow: false },
        ]);
    });

    it("a node without a state block gets StateNotEnabled", async () => {
        let error;
        const handler = nodeHandler(async (ctx) => {
            try {
                ctx.state.pipeline();
            } catch (err) {
                error = err;
            }
            return {};
        });
        await handler(makeEvent());
        assert.equal(error?.name, "StateNotEnabled");
    });
});
