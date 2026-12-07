/**
 * Outbound-call recording in the JS runtime — the peer of Python's
 * tests/test_call_recorder.py. Same document, same redaction, same limits.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test call_recorder.test.mjs
 */

import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

import { INSTANCE_ID, installHarness, makeEvent, uriFor } from "./harness.mjs";

const rec = await import("./call_recorder.ts");
const { signedFetch } = await import("./http.ts");
const { ModelsClient } = await import("./models.ts");
const { nodeHandler, NodePermanentError } = await import("./index.ts");

const PRESIGNED =
    "https://bucket.s3.amazonaws.com/a.mp4?X-Amz-Algorithm=AWS4-HMAC-SHA256" +
    "&X-Amz-Credential=AKIA%2F20260101&X-Amz-Signature=deadbeef&X-Amz-Security-Token=tok";

beforeEach(() => rec._resetForTests());
afterEach(() => rec._resetForTests());

describe("call recorder", () => {
    it("records nothing outside a recording", () => {
        rec.record({ kind: "http", target: "x", operation: "GET" });
        assert.equal(rec.stop(), null);
    });

    it("strips presigned-URL signatures everywhere", async () => {
        await rec.start();
        rec.record({ kind: "models", target: PRESIGNED, operation: "POST", request: { body: { u: PRESIGNED, n: [PRESIGNED] } } });
        const doc = JSON.stringify(rec.stop());
        assert.ok(!doc.includes("deadbeef") && !doc.includes("AKIA") && !doc.includes("=tok"));
        assert.ok(doc.includes("X-Amz-Signature=REDACTED"));
        assert.ok(doc.includes("https://bucket.s3.amazonaws.com/a.mp4"));
    });

    it("redacts credential keys and keeps only allowlisted headers", async () => {
        await rec.start();
        rec.record({ kind: "http", target: "t", operation: "POST", request: { password: "p", Authorization: "Bearer x", ok: 1 } });
        assert.deepEqual(rec.stop().calls[0].request, { password: "REDACTED", Authorization: "REDACTED", ok: 1 });
        assert.deepEqual(
            rec.headers({ Authorization: "AWS4", "x-amz-security-token": "t", "Content-Type": "application/json" }),
            { "Content-Type": "application/json" },
        );
    });

    it("summarises bytes and streams, truncates long strings", async () => {
        await rec.start();
        rec.record({
            kind: "aws",
            target: "s3",
            operation: "PutObject",
            request: { Body: new Uint8Array(12), Long: "x".repeat(rec.MAX_STRING_CHARS + 5), S: { pipe() {} } },
        });
        const req = rec.stop().calls[0].request;
        assert.equal(req.Body, "<12 bytes>");
        assert.match(req.Long, /truncated/);
        assert.match(req.S, /^<stream/);
    });

    it("keeps at most MAX_CALLS and counts the rest", async () => {
        await rec.start();
        for (let i = 0; i < rec.MAX_CALLS + 3; i++) rec.record({ kind: "http", target: `u${i}`, operation: "GET" });
        const doc = rec.stop();
        assert.equal(doc.calls.length, rec.MAX_CALLS);
        assert.equal(doc.omitted, 3);
        assert.equal(doc.count, rec.MAX_CALLS + 3);
    });

    it("honours the kill switch", async () => {
        process.env.MEDIALAKE_RECORD_CALLS = "off";
        try {
            await rec.start();
            rec.record({ kind: "http", target: "x", operation: "GET" });
            assert.equal(rec.stop(), null);
        } finally {
            delete process.env.MEDIALAKE_RECORD_CALLS;
        }
    });

    it("uses the same schema, limits and header allowlist as the Python recorder", () => {
        const here = path.dirname(fileURLToPath(import.meta.url));
        const py = readFileSync(
            path.resolve(here, "../../../node-middleware-python/python/medialake_node_core/call_recorder.py"),
            "utf8",
        );
        assert.ok(py.includes(`SCHEMA = "${rec.SCHEMA}"`));
        assert.ok(py.includes(`MAX_CALLS = ${rec.MAX_CALLS}`));
        assert.ok(py.includes("MAX_STRING_CHARS = 16 * 1024") && rec.MAX_STRING_CHARS === 16 * 1024);
        assert.ok(py.includes("MAX_DOCUMENT_BYTES = 2 * 1024 * 1024") && rec.MAX_DOCUMENT_BYTES === 2 * 1024 * 1024);
        for (const h of ["content-type", "x-amzn-requestid", "idempotency-key", "retry-after"]) {
            assert.ok(py.includes(`"${h}"`), `python allowlist lacks ${h}`);
            assert.deepEqual(Object.keys(rec.headers({ [h]: "v" })), [h]);
        }
    });
});

describe("capture: signedFetch and the Models client", () => {
    it("records the request sent and the response, leaving the body unread for the caller", async () => {
        await rec.start();
        const fetchFn = async () =>
            new Response(JSON.stringify({ ok: true }), { status: 201, headers: { "Content-Type": "application/json" } });
        const resp = await signedFetch(
            "https://svc.example/v1/things",
            { method: "POST", body: JSON.stringify({ a: 1 }), headers: { "Content-Type": "application/json" } },
            { fetchFn },
        );
        assert.deepEqual(await resp.json(), { ok: true }); // the caller can still read it
        const [call] = rec.stop().calls;
        assert.equal(call.kind, "http");
        assert.equal(call.status, 201);
        assert.deepEqual(call.request.body, { a: 1 });
        assert.deepEqual(call.response.body, { ok: true });
        assert.ok(!("Authorization" in call.request.headers) && !("authorization" in call.request.headers));
    });

    it("records a transport failure as an error", async () => {
        await rec.start();
        await assert.rejects(
            signedFetch("https://svc.example/x", { method: "GET" }, { fetchFn: async () => { throw new TypeError("fetch failed"); } }),
        );
        const [call] = rec.stop().calls;
        assert.match(call.error, /TypeError: fetch failed/);
    });

    it("labels Models Service calls as models, with the path as the operation", async () => {
        const fetchFn = async () => new Response(JSON.stringify({ data: { jobId: "j1" } }), { status: 200 });
        const client = new ModelsClient({ baseUrl: "https://models.example", tenantId: "t", correlationId: "c", fetchFn });
        await rec.start();
        await client.invoke("fal/fal-ai/wizper", { audioUrl: PRESIGNED });
        const doc = rec.stop();
        const call = doc.calls.find((c) => c.kind === "models");
        assert.ok(call, "a models call was recorded");
        assert.match(call.operation, /^POST \/v1\//);
        assert.ok(!JSON.stringify(call).includes("deadbeef"));
    });
});

describe("capture: AWS SDK v3", () => {
    it("wraps Client.prototype.send: records commands in the window, passes through outside it", async () => {
        class Client {
            constructor() {
                this.config = { serviceId: "MediaConvert", region: async () => "us-east-1" };
            }
            async send(command) {
                if (command.input.fail) {
                    const e = new Error("bad job");
                    e.name = "BadRequestException";
                    e.$metadata = { httpStatusCode: 400 };
                    throw e;
                }
                return { Job: { Id: "j1" }, $metadata: { httpStatusCode: 201, requestId: "r1" } };
            }
        }
        class CreateJobCommand {
            constructor(input) {
                this.input = input;
            }
        }
        await rec.installSdkHook(async () => ({ Client }));
        const c = new Client();
        await c.send(new CreateJobCommand({ Role: "x" })); // outside: not recorded
        await rec.start();
        await c.send(new CreateJobCommand({ Role: "arn:role" }));
        await assert.rejects(c.send(new CreateJobCommand({ fail: true })));
        const calls = rec.stop().calls;
        assert.equal(calls.length, 2);
        assert.deepEqual(
            calls.map((x) => [x.kind, x.target, x.operation, x.status]),
            [
                ["aws", "mediaconvert (us-east-1)", "CreateJob", 201],
                ["aws", "mediaconvert (us-east-1)", "CreateJob", 400],
            ],
        );
        assert.deepEqual(calls[0].response, { Job: { Id: "j1" }, _request_id: "r1" });
        assert.match(calls[1].error, /BadRequestException: bad job/);
    });
});

describe("nodeHandler persists calls.json", () => {
    let h;
    beforeEach(() => {
        h = installHarness();
    });
    afterEach(() => h.restore());

    const CALLS_URI = uriFor(`nodes/${INSTANCE_ID}/calls.json`);
    const fetchOk = async () => new Response("{}", { status: 200 });

    it("writes the handler's calls and reports the calls document", async () => {
        const handler = nodeHandler(async () => {
            await signedFetch("https://svc.example/ping", { method: "GET" }, { fetchFn: fetchOk });
            return {};
        });
        await handler(makeEvent());
        const doc = h.written()[CALLS_URI].value;
        assert.equal(doc.schema, rec.SCHEMA);
        assert.deepEqual(doc.calls.map((c) => c.target), ["https://svc.example/ping"]);
        assert.equal(h.detailOf("NodeRunCompleted").document_uris.calls, CALLS_URI);
    });

    it("writes it on failure too", async () => {
        const handler = nodeHandler(async () => {
            await signedFetch("https://svc.example/ping", { method: "GET" }, { fetchFn: fetchOk });
            throw new NodePermanentError("no");
        });
        await assert.rejects(handler(makeEvent()));
        assert.ok(h.written()[CALLS_URI]);
    });

    it("writes nothing when the handler made no calls", async () => {
        await nodeHandler(async () => ({}))(makeEvent());
        assert.equal(h.written()[CALLS_URI], undefined);
    });
});
