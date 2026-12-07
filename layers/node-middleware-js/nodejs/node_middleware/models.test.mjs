/**
 * Smoke tests for ModelsClient after refactor to signedFetch.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test models.test.mjs
 *
 * Node 24 native type-stripping allows direct .ts import without a build step.
 */

import { describe, it } from "node:test";
import assert from "node:assert/strict";

const { ModelsClient, ModelInvocationError } = await import("./index.ts");

// ---------------------------------------------------------------------------
// Helper: build a ModelsClient with an injected fetchFn
// ---------------------------------------------------------------------------

function makeClient(fetchFn, overrides = {}) {
    return new ModelsClient({
        baseUrl: "https://models.execute-api.us-east-1.amazonaws.com",
        tenantId: "tenant-smoke",
        correlationId: "corr-smoke-001",
        fetchFn,
        ...overrides,
    });
}

// ---------------------------------------------------------------------------
// 1. invoke() — POSTs to MODELS_SERVICE_URL via injected fetchFn
// ---------------------------------------------------------------------------

describe("ModelsClient.invoke — uses injected fetchFn", () => {
    it("POSTs to /v1/models/invoke and returns data payload", async () => {
        const calls = [];

        const fetchFn = async (url, init) => {
            calls.push({ url, method: init.method, body: JSON.parse(init.body), headers: init.headers });
            return new Response(
                JSON.stringify({ data: { result: "smoke-ok", tokens: 42 } }),
                { status: 200, headers: { "Content-Type": "application/json" } },
            );
        };

        const client = makeClient(fetchFn);
        const result = await client.invoke("gpt-4o", { messages: [{ role: "user", content: "hi" }] });

        assert.equal(calls.length, 1, "exactly one fetch call");
        assert.ok(
            calls[0].url.endsWith("/v1/models/invoke"),
            `URL should end with /v1/models/invoke, got: ${calls[0].url}`,
        );
        assert.equal(calls[0].method, "POST");
        assert.equal(calls[0].body.model, "gpt-4o");

        // Headers forwarded
        const headers = calls[0].headers;
        const h = (k) => (headers instanceof Headers ? headers.get(k) : headers[k]);
        assert.equal(h("X-Tenant-Id"), "tenant-smoke");
        assert.equal(h("X-Correlation-Id"), "corr-smoke-001");

        // Return value: unwrapped data
        assert.equal(result.result, "smoke-ok");
        assert.equal(result.tokens, 42);
    });

    it("throws ModelInvocationError on non-2xx", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify({ error: { code: "QUOTA_EXCEEDED", message: "Rate limit" } }),
                { status: 429 },
            );

        const client = makeClient(fetchFn);
        await assert.rejects(
            () => client.invoke("gpt-4o", {}),
            (err) => {
                assert.ok(err instanceof ModelInvocationError, "should be ModelInvocationError");
                assert.equal(err.statusCode, 429);
                assert.equal(err.code, "QUOTA_EXCEEDED");
                return true;
            },
        );
    });
});

// ---------------------------------------------------------------------------
// 2. embed() — POSTs to /v1/models/embed
// ---------------------------------------------------------------------------

describe("ModelsClient.embed — uses injected fetchFn", () => {
    it("POSTs to /v1/models/embed and returns data", async () => {
        const calls = [];

        const fetchFn = async (url, init) => {
            calls.push({ url, method: init.method });
            return new Response(
                JSON.stringify({ data: { embeddings: [[0.1, 0.2]] } }),
                { status: 200 },
            );
        };

        const client = makeClient(fetchFn);
        const result = await client.embed("text-embed-3", [{ text: "hello" }]);

        assert.ok(calls[0].url.endsWith("/v1/models/embed"));
        assert.equal(calls[0].method, "POST");
        assert.deepEqual(result.embeddings, [[0.1, 0.2]]);
    });
});

// ---------------------------------------------------------------------------
// 3. getJob() — GETs /v1/models/jobs/{id}
// ---------------------------------------------------------------------------

describe("ModelsClient.getJob — uses injected fetchFn", () => {
    it("GETs /v1/models/jobs/{jobId}", async () => {
        const calls = [];

        const fetchFn = async (url, init) => {
            calls.push({ url, method: init.method });
            return new Response(
                JSON.stringify({ data: { jobId: "job-abc", status: "completed" } }),
                { status: 200 },
            );
        };

        const client = makeClient(fetchFn);
        const result = await client.getJob("job-abc");

        assert.ok(calls[0].url.endsWith("/v1/models/jobs/job-abc"));
        assert.equal(calls[0].method, "GET");
        assert.equal(result.jobId, "job-abc");
        assert.equal(result.status, "completed");
    });

    it("throws when jobId is empty", async () => {
        const client = makeClient(async () => new Response("{}", { status: 200 }));
        await assert.rejects(
            () => client.getJob(""),
            (err) => err instanceof ModelInvocationError,
        );
    });
});

// ---------------------------------------------------------------------------
// 4. Missing baseUrl
// ---------------------------------------------------------------------------

describe("ModelsClient — missing MODELS_SERVICE_URL", () => {
    it("throws ModelInvocationError when baseUrl is empty", async () => {
        const client = new ModelsClient({
            baseUrl: "",
            tenantId: "t",
            correlationId: "c",
            fetchFn: async () => new Response("{}", { status: 200 }),
        });

        await assert.rejects(
            () => client.invoke("gpt-4o", {}),
            (err) => {
                assert.ok(err instanceof ModelInvocationError);
                assert.ok(err.message.includes("MODELS_SERVICE_URL"));
                return true;
            },
        );
    });
});


describe("ModelsClient — caller context", () => {
    /**
     * `X-Source-Service: pipeline-node` alone cannot distinguish one node from
     * another, so per-node and per-pipeline spend were unattributable. These
     * tests pin that every verb carries the node's ids, and that a new verb
     * cannot ship unattributed by omission.
     */
    function capturingClient(callerContext) {
        const calls = [];
        const fetchFn = async (url, init) => {
            calls.push({ url, body: init?.body ? JSON.parse(init.body) : undefined });
            return {
                status: 200,
                ok: true,
                json: async () => ({ data: {} }),
            };
        };
        const client = new ModelsClient({
            baseUrl: "https://api.example.com",
            tenantId: "t-1",
            correlationId: "c-1",
            callerContext,
            fetchFn,
        });
        return { client, calls };
    }

    const CTX = { pipelineId: "p-1", nodeId: "n-1", executionId: "e-1" };

    it("attaches the node ids to invoke", async () => {
        const { client, calls } = capturingClient(CTX);
        await client.invoke("default-chat", { messages: [] });
        assert.deepEqual(calls[0].body.callerContext, CTX);
    });

    it("attaches them to every verb, not just invoke", async () => {
        const { client, calls } = capturingClient(CTX);
        await client.invoke("default-chat", { messages: [] });
        await client.embed("default-embed", [{ text: "x" }]);
        await client.generateImage("default-image", "a cat");
        for (const call of calls) {
            assert.deepEqual(call.body.callerContext, CTX);
        }
    });

    it("sends nothing when no context was configured", async () => {
        // Backward compatible: a client built without ids behaves exactly as before.
        const { client, calls } = capturingClient(undefined);
        await client.invoke("default-chat", { messages: [] });
        assert.equal(calls[0].body.callerContext, undefined);
    });

    it("omits empty ids rather than sending them blank", async () => {
        const { client, calls } = capturingClient({
            pipelineId: "p-1",
            nodeId: "",
            executionId: undefined,
        });
        assert.deepEqual(calls.length, 0);
        await client.invoke("default-chat", { messages: [] });
        assert.deepEqual(calls[0].body.callerContext, { pipelineId: "p-1" });
    });

    it("sends nothing when every id is empty", async () => {
        const { client, calls } = capturingClient({ pipelineId: "", nodeId: "" });
        await client.invoke("default-chat", { messages: [] });
        assert.equal(calls[0].body.callerContext, undefined);
    });

    it("does not override a caller that set its own context", async () => {
        const { client, calls } = capturingClient(CTX);
        const own = { pipelineId: "p-explicit", nodeId: "n-explicit" };
        // No public verb sets `callerContext` on its own body today, so the branch
        // is reached through the shared transport directly — which is the whole
        // point of it: it exists so a future verb that DOES set its own context
        // keeps it. Going through `invoke()` here would assert nothing, because
        // the body it builds never carries the key.
        await client.post("/v1/models/invoke", { messages: [], callerContext: own });
        assert.deepEqual(calls[0].body.callerContext, own);
        assert.notDeepEqual(calls[0].body.callerContext, CTX);
    });

    it("leaves a GET without a body alone", async () => {
        const { client, calls } = capturingClient(CTX);
        await client.getJob("job-1");
        assert.equal(calls[0].body, undefined);
    });
});

// ---------------------------------------------------------------------------
// Idempotency key
//
// A queued invocation can hold a model for fifteen minutes and bill for all of
// it, so a retry that starts a second one is a real cost. Both Step Functions
// (retrying a node) and the transport (retrying a timed-out request) produce
// retries routinely, so this key is what stands between normal operation and
// paying twice.
// ---------------------------------------------------------------------------

describe("ModelsClient — idempotency key", () => {
    const pipelineContext = { pipelineId: "p-1", nodeId: "n-1", executionId: "e-1" };

    function capturingClient(overrides = {}) {
        const calls = [];
        const fetchFn = async (url, init) => {
            calls.push({ headers: init.headers });
            return new Response(JSON.stringify({ data: { ok: true } }), {
                status: 200,
                headers: { "Content-Type": "application/json" },
            });
        };
        const client = makeClient(fetchFn, { callerContext: pipelineContext, ...overrides });
        return { client, calls };
    }

    const keys = (calls) => calls.map((c) => c.headers["Idempotency-Key"]);

    it("sends a key when the node has an execution identity", async () => {
        const { client, calls } = capturingClient();
        await client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });
        assert.ok(keys(calls)[0], "expected an Idempotency-Key header");
    });

    it("gives two different calls different keys", async () => {
        // The bodies are IDENTICAL. A body hash would collapse these into one job,
        // which is why the key uses a per-call index instead.
        const { client, calls } = capturingClient();
        await client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });
        await client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });
        const [first, second] = keys(calls);
        assert.notEqual(first, second);
    });

    it("reproduces the same keys when a node is retried", async () => {
        // The money case: a Step Functions node retry builds a new client with the
        // same execution and node ids, so its call sequence must derive the same
        // keys and dedupe against the original attempt.
        const first = capturingClient();
        await first.client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });

        const retry = capturingClient();
        await retry.client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });

        assert.deepEqual(keys(first.calls), keys(retry.calls));
    });

    it("gives a different execution different keys", async () => {
        const a = capturingClient();
        const b = capturingClient({
            callerContext: { pipelineId: "p-1", nodeId: "n-1", executionId: "e-2" },
        });
        await a.client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });
        await b.client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });
        assert.notDeepEqual(keys(a.calls), keys(b.calls));
    });

    it("sends no key without an execution identity", async () => {
        // Nothing stable to key on, so the service derives its own as a backstop
        // rather than this inventing one.
        const { client, calls } = capturingClient({ callerContext: undefined });
        await client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });
        assert.equal(keys(calls)[0], undefined);
    });

    // `nodeId` is the node TYPE. Two instances of one node in one pipeline keyed on it
    // presented the same key, and the Models Service handed the second the first one's
    // job — observed live on the Python side, where an identification submit received
    // the detection job and its wait hung on it.
    it("gives two instances of one node type different keys", async () => {
        const detect = capturingClient({ instanceId: "n_detect_submit" });
        const identify = capturingClient({ instanceId: "n_identify_submit" });
        await detect.client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });
        await identify.client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });
        assert.notDeepEqual(keys(detect.calls), keys(identify.calls));
    });

    it("keeps a retried instance on the same key", async () => {
        const first = capturingClient({ instanceId: "n_detect_submit" });
        const retry = capturingClient({ instanceId: "n_detect_submit" });
        await first.client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });
        await retry.client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });
        assert.deepEqual(keys(first.calls), keys(retry.calls));
    });

    it("keys on the node type when no instance id is known, as before", async () => {
        const { createHash } = await import("node:crypto");
        const { client, calls } = capturingClient();
        await client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });
        assert.equal(keys(calls)[0], createHash("sha256").update("e-1:n-1::0").digest("hex"));
    });

    it("never sends the instance id as attribution", async () => {
        const bodies = [];
        const fetchFn = async (url, init) => {
            bodies.push(JSON.parse(init.body));
            return new Response(JSON.stringify({ data: { ok: true } }), {
                status: 200,
                headers: { "Content-Type": "application/json" },
            });
        };
        const client = makeClient(fetchFn, { callerContext: pipelineContext, instanceId: "n_detect_submit" });
        await client.invoke({ kind: "alias", aliasId: "a-1" }, { messages: [] });
        assert.deepEqual(bodies[0].callerContext, pipelineContext);
    });
});
