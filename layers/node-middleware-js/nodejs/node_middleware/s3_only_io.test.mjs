/**
 * Guard: a node's output reaches the next step through S3, never the Lambda response.
 *
 * Mirrors layers/node-middleware-python/tests/test_s3_only_io.py. The compiled state
 * machine selects only control keys from a node's result
 * (backend/tests/pipelines/infra/test_s3_only_step_io.py); this pins that whatever a JS
 * handler returns is written to nodes/{instance_id}/output.json and the response carries
 * only the reference and control scalars.
 */

import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";

import { installHarness, makeEvent, uriFor } from "./harness.mjs";

const { nodeHandler, NodeOutput } = await import("./index.ts");

const RESPONSE_KEYS = new Set(["payload_uri", "status", "correlation_id", "routed_to"]);

let h;
beforeEach(() => {
    h = installHarness();
});
afterEach(() => {
    h.restore();
});

describe("S3-only step I/O", () => {
    it("writes a large output to S3 and returns only its reference", async () => {
        const rows = Array.from({ length: 2000 }, (_, i) => ({ i, text: "x".repeat(200) }));
        const handler = nodeHandler(async () => new NodeOutput({ data: { rows } }));
        const response = await handler(makeEvent());

        for (const key of Object.keys(response)) {
            assert.ok(RESPONSE_KEYS.has(key), `response carries ${key}`);
        }
        assert.ok(JSON.stringify(response).length < 2048);
        const outputUri = uriFor("nodes/n_probe/output.json");
        assert.equal(response.payload_uri, outputUri);
        assert.deepEqual(h.written()[outputUri].value.data.rows.length, 2000);
    });

    it("keeps a plain object return out of the response too", async () => {
        const handler = nodeHandler(async () => ({ secret_sauce: "y".repeat(10_000) }));
        const response = await handler(makeEvent());
        assert.ok(!JSON.stringify(response).includes("secret_sauce"));
    });
});
