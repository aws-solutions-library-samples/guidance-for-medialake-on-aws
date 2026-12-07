/**
 * Tests for S3Helpers — execution-prefix enforcement parity with the Python
 * middleware (writes outside the execution scope throw).
 *
 * Mirrors layers/node-middleware-python/tests/test_s3_helpers.py:
 * - parse_s3_uri behavior (basic / non-s3 / missing bucket)
 * - executionPrefix contract shape
 * - path builders for the well-known per-node files
 * - putJson/putBytes throw PrefixViolationError outside the prefix
 * - writes inside the prefix succeed and stamp the correlation id
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test s3.test.mjs
 */

import { describe, it } from "node:test";
import assert from "node:assert/strict";

const {
    S3Helpers,
    PrefixViolationError,
    parseS3Uri,
    CORRELATION_METADATA_KEY,
    NodeContractError,
    classifyError,
} = await import("./index.ts");

const DATA_BUCKET = "media-lake-data";
const TENANT_ID = "tenant-1";
const PIPELINE_ID = "pipe-1";
const EXECUTION_ID = "exec-1";

function makeTransport() {
    const puts = [];
    const copies = [];
    const objects = new Map();
    return {
        puts,
        objects,
        async putObject(params) {
            puts.push(params);
            objects.set(`${params.bucket}/${params.key}`, params);
        },
        copies,
        async copyObject(params) {
            const src = objects.get(`${params.sourceBucket}/${params.sourceKey}`);
            if (!src) {
                const err = new Error("NoSuchKey");
                err.name = "NoSuchKey";
                throw err;
            }
            copies.push(params);
            objects.set(`${params.bucket}/${params.key}`, {
                bucket: params.bucket,
                key: params.key,
                body: src.body,
                contentType: params.contentType ?? src.contentType,
                metadata: params.metadata,
            });
        },
        async getObject({ bucket, key }) {
            const obj = objects.get(`${bucket}/${key}`);
            if (!obj) {
                const err = new Error("NoSuchKey");
                err.name = "NoSuchKey";
                throw err;
            }
            // The transport contract is BYTES, not a string: media nodes read
            // images and video through this same primitive and a UTF-8 decode
            // on the way through would corrupt them. getJson decodes on top.
            return obj.body;
        },
    };
}

function makeHelpers(transport = makeTransport()) {
    return new S3Helpers({
        bucket: DATA_BUCKET,
        tenantId: TENANT_ID,
        pipelineId: PIPELINE_ID,
        executionId: EXECUTION_ID,
        correlationId: "corr-1",
        transport,
    });
}

// ---------------------------------------------------------------------------
// parseS3Uri
// ---------------------------------------------------------------------------

describe("parseS3Uri", () => {
    it("splits a basic uri", () => {
        assert.deepEqual(parseS3Uri("s3://bucket/key/file.json"), {
            bucket: "bucket",
            key: "key/file.json",
        });
    });

    it("rejects non-s3 uris", () => {
        assert.throws(() => parseS3Uri("https://example.com/file.json"), /Not an s3:\/\/ URI/);
    });

    it("rejects uris without a bucket", () => {
        assert.throws(() => parseS3Uri("s3:///key"), /missing bucket/);
    });
});

// ---------------------------------------------------------------------------
// Prefix + path builders (contract parity with Python S3Helpers)
// ---------------------------------------------------------------------------

describe("S3Helpers — execution prefix and path builders", () => {
    it("executionPrefix matches the contract", () => {
        const helpers = makeHelpers();
        assert.equal(
            helpers.executionPrefix,
            `executions/${TENANT_ID}/${PIPELINE_ID}/${EXECUTION_ID}/`,
        );
    });

    it("path builders compose the six well-known per-node files", () => {
        const helpers = makeHelpers();
        const instance = "inst-xyz";
        const prefix = `s3://${DATA_BUCKET}/executions/${TENANT_ID}/${PIPELINE_ID}/${EXECUTION_ID}/nodes/${instance}`;
        assert.equal(helpers.nodeInputUri(instance), `${prefix}/input.json`);
        assert.equal(helpers.nodeOutputUri(instance), `${prefix}/output.json`);
        assert.equal(helpers.nodeMetadataUri(instance), `${prefix}/metadata.json`);
        assert.equal(helpers.nodeErrorUri(instance), `${prefix}/error.json`);
        assert.equal(helpers.nodeArtifactUri(instance, "thumb.png"), `${prefix}/artifacts/thumb.png`);
    });
});

// ---------------------------------------------------------------------------
// Prefix enforcement — writes outside the execution scope throw
// ---------------------------------------------------------------------------

describe("S3Helpers — prefix enforcement (Python parity)", () => {
    it("putJson outside the execution prefix throws PrefixViolationError", async () => {
        const transport = makeTransport();
        const helpers = makeHelpers(transport);
        const badUri = `s3://${DATA_BUCKET}/outside/the/execution/prefix.json`;

        await assert.rejects(
            () => helpers.putJson(badUri, { a: 1 }),
            (err) => {
                assert.ok(err instanceof PrefixViolationError);
                assert.match(err.message, /S3 write outside execution prefix/);
                return true;
            },
        );
        assert.equal(transport.puts.length, 0, "nothing must be written on violation");
    });

    it("a write into another tenant's execution prefix throws", async () => {
        const transport = makeTransport();
        const helpers = makeHelpers(transport);
        const otherTenant = `s3://${DATA_BUCKET}/executions/other-tenant/${PIPELINE_ID}/${EXECUTION_ID}/nodes/i/output.json`;

        await assert.rejects(() => helpers.putJson(otherTenant, {}), PrefixViolationError);
        assert.equal(transport.puts.length, 0);
    });

    it("a write to a different bucket throws even with a matching key", async () => {
        const transport = makeTransport();
        const helpers = makeHelpers(transport);
        const wrongBucket = `s3://another-bucket/executions/${TENANT_ID}/${PIPELINE_ID}/${EXECUTION_ID}/nodes/i/output.json`;

        await assert.rejects(() => helpers.putBytes(wrongBucket, new Uint8Array([1]), "application/octet-stream"), PrefixViolationError);
        assert.equal(transport.puts.length, 0);
    });

    it("PrefixViolationError is a NodeContractError and classifies non-retryable", () => {
        const err = new PrefixViolationError({
            bucket: DATA_BUCKET,
            key: "outside/key",
            expectedPrefix: "s3://b/executions/t/p/e/",
        });
        assert.ok(err instanceof NodeContractError, "must extend NodeContractError");
        assert.equal(err.name, "PrefixViolationError");
        const { errorClass, retryable, classified } = classifyError(err);
        assert.equal(errorClass, "NodeContractError");
        assert.equal(retryable, false);
        assert.equal(classified, true);
    });
});

// ---------------------------------------------------------------------------
// Writes inside the prefix succeed + correlation stamp
// ---------------------------------------------------------------------------

describe("S3Helpers — writes inside the execution prefix", () => {
    it("putJson writes the object with the correlation id stamped", async () => {
        const transport = makeTransport();
        const helpers = makeHelpers(transport);
        const uri = helpers.nodeOutputUri("inst-1");

        await helpers.putJson(uri, { hello: "world" });

        assert.equal(transport.puts.length, 1);
        const put = transport.puts[0];
        assert.equal(put.bucket, DATA_BUCKET);
        assert.ok(put.key.startsWith(helpers.executionPrefix));
        assert.equal(put.contentType, "application/json");
        assert.equal(put.metadata[CORRELATION_METADATA_KEY], "corr-1");
        assert.deepEqual(JSON.parse(new TextDecoder().decode(put.body)), { hello: "world" });
    });

    it("getJson round-trips a written object", async () => {
        const transport = makeTransport();
        const helpers = makeHelpers(transport);
        const uri = helpers.nodeInputUri("inst-2");

        await helpers.putJson(uri, { data: { x: 1 } });
        const back = await helpers.getJson(uri);

        assert.deepEqual(back, { data: { x: 1 } });
    });

    it("putBytes retries once on a transient failure", async () => {
        let attempts = 0;
        const transport = {
            async putObject() {
                attempts += 1;
                if (attempts === 1) throw new Error("transient");
            },
            async getObject() {
                throw new Error("unused");
            },
        };
        const helpers = makeHelpers(transport);

        await helpers.putBytes(
            helpers.nodeArtifactUri("inst-3", "a.bin"),
            new Uint8Array([1, 2, 3]),
            "application/octet-stream",
        );
        assert.equal(attempts, 2, "1 retry = 2 total attempts");
    });

    it("putBytes surfaces the error after exhausting retries", async () => {
        let attempts = 0;
        const transport = {
            async putObject() {
                attempts += 1;
                throw new Error("still failing");
            },
            async getObject() {
                throw new Error("unused");
            },
        };
        const helpers = makeHelpers(transport);

        await assert.rejects(
            () =>
                helpers.putBytes(
                    helpers.nodeArtifactUri("inst-4", "b.bin"),
                    new Uint8Array([1]),
                    "application/octet-stream",
                ),
            /still failing/,
        );
        assert.equal(attempts, 2);
    });
});

// ---------------------------------------------------------------------------
// Reads — deliberately NOT prefix-enforced
// ---------------------------------------------------------------------------

describe("S3Helpers — reads", () => {
    it("getBytes returns the raw bytes unchanged", async () => {
        const transport = makeTransport();
        const helpers = makeHelpers(transport);
        // Bytes that are NOT valid UTF-8 — a decode on the way through would
        // corrupt them, which is exactly what media nodes cannot tolerate.
        const raw = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 0x00, 0x10]);
        const uri = helpers.nodeArtifactUri("inst-read", "frame.jpg");
        await helpers.putBytes(uri, raw, "image/jpeg");

        const roundTripped = await helpers.getBytes(uri);
        assert.deepEqual([...roundTripped], [...raw]);
    });

    it("getBytes reads OUTSIDE the execution prefix", async () => {
        // A node's SOURCE media legitimately lives elsewhere (a connector
        // bucket, the derived bucket). The prefix invariant guards WRITES;
        // reads are bounded by the Lambda's IAM policy instead. Mirrors the
        // Python S3Helpers.get_json, which is likewise unguarded.
        const transport = makeTransport();
        const helpers = makeHelpers(transport);
        transport.objects.set("some-other-bucket/incoming/original.mxf", {
            bucket: "some-other-bucket",
            key: "incoming/original.mxf",
            body: new Uint8Array([1, 2, 3]),
        });

        const bytes = await helpers.getBytes("s3://some-other-bucket/incoming/original.mxf");
        assert.deepEqual([...bytes], [1, 2, 3]);
    });

    it("a write to that same outside location still throws", async () => {
        const helpers = makeHelpers();
        await assert.rejects(
            () => helpers.putJson("s3://some-other-bucket/incoming/x.json", { a: 1 }),
            /PrefixViolation|outside execution prefix/,
        );
    });
});

// ---------------------------------------------------------------------------
// Publishing managed essence — stage in the step folder, then copy
//
// Mirrors the Python tests of the same name. These pin the rule that overrules
// design decision #7: a node's media output lands in its own step folder FIRST
// and reaches its managed home by copy, so the evidence is still inspectable
// after the execution finishes.
// ---------------------------------------------------------------------------

const CONTENT_BUCKET = "media-lake-content";
const MANAGED_KEY = `tenant/${TENANT_ID}/assets/asset-1/representations/rep-abc123/v1/proxy.webp`;
const MANAGED_URI = `s3://${CONTENT_BUCKET}/${MANAGED_KEY}`;

describe("S3Helpers — publishing managed essence", () => {
    it("stages the bytes in the step folder", async () => {
        // The staged copy is the whole point — without it the step inspector
        // has nothing to show for the step that produced the media.
        const transport = makeTransport();
        const helpers = makeHelpers(transport);
        await helpers.publishManagedBytes({
            instanceId: "inst-pub",
            name: "proxy.webp",
            body: new Uint8Array([0x52, 0x49, 0x46, 0x46]),
            contentType: "image/webp",
            destinationUri: MANAGED_URI,
        });

        const stagedUri = helpers.nodeArtifactUri("inst-pub", "proxy.webp");
        const staged = await helpers.getBytes(stagedUri);
        assert.deepEqual([...staged], [0x52, 0x49, 0x46, 0x46]);
        assert.equal(transport.puts[0].contentType, "image/webp");
        assert.equal(transport.puts[0].metadata[CORRELATION_METADATA_KEY], "corr-1");
    });

    it("also lands the managed copy", async () => {
        // Staging must not cost the canonical copy: the managed object is what
        // the representation record points at.
        const transport = makeTransport();
        const helpers = makeHelpers(transport);
        const returned = await helpers.publishManagedBytes({
            instanceId: "inst-pub",
            name: "proxy.webp",
            body: new Uint8Array([1, 2, 3]),
            contentType: "image/webp",
            destinationUri: MANAGED_URI,
        });

        assert.equal(returned, MANAGED_URI);
        assert.equal(transport.copies.length, 1);
        assert.equal(transport.copies[0].bucket, CONTENT_BUCKET);
        assert.equal(transport.copies[0].key, MANAGED_KEY);
        assert.equal(transport.copies[0].contentType, "image/webp");
        assert.equal(transport.copies[0].metadata[CORRELATION_METADATA_KEY], "corr-1");
        const managed = await helpers.getBytes(MANAGED_URI);
        assert.deepEqual([...managed], [1, 2, 3]);
    });

    it("publishes by server-side copy, not by re-uploading the bytes", async () => {
        // A re-PutObject would double the egress on every proxy and lose the
        // guarantee that the published object is the staged object.
        const transport = makeTransport();
        const helpers = makeHelpers(transport);
        await helpers.publishManagedBytes({
            instanceId: "inst-pub",
            name: "proxy.webp",
            body: new Uint8Array([1]),
            contentType: "image/webp",
            destinationUri: MANAGED_URI,
        });
        assert.equal(transport.puts.length, 1, "exactly one PutObject — the staged write");
        assert.equal(transport.copies.length, 1, "the managed copy is a CopyObject");
    });

    it("allows a destination OUTSIDE the execution prefix", async () => {
        // The destination is deliberately exempt from the execution-prefix check — a managed
        // representation lives in the content bucket, not under the execution
        // prefix. Only the SOURCE of the copy is prefix-enforced.
        const helpers = makeHelpers(makeTransport());
        await helpers.publishManagedBytes({
            instanceId: "inst-pub",
            name: "proxy.webp",
            body: new Uint8Array([1]),
            contentType: "image/webp",
            destinationUri: MANAGED_URI,
        }); // must not reject
    });

    it("copyToManaged rejects a source outside the execution prefix", async () => {
        // A copy is only trustworthy as a publish step if what it copies was
        // itself written under the invariant. Without this, copyToManaged is a
        // laundering route for arbitrary reads-then-writes.
        const helpers = makeHelpers(makeTransport());
        await assert.rejects(
            () =>
                helpers.copyToManaged({
                    stagedUri: `s3://${DATA_BUCKET}/executions/other-tenant/p/e/nodes/x/proxy.webp`,
                    destinationUri: MANAGED_URI,
                }),
            /PrefixViolation|outside execution prefix/,
        );
    });

    it("copyToManaged publishes an already-staged object", async () => {
        // Producers whose bytes are already staged (a tool that wrote to the
        // step folder, or a prefix of many tiles) publish through this half.
        const transport = makeTransport();
        const helpers = makeHelpers(transport);
        const stagedUri = helpers.nodeArtifactUri("inst-pub", "tile.webp");
        await helpers.putBytes(stagedUri, new Uint8Array([9, 9]), "image/webp");

        await helpers.copyToManaged({
            stagedUri,
            destinationUri: MANAGED_URI,
            contentType: "image/webp",
        });

        const managed = await helpers.getBytes(MANAGED_URI);
        assert.deepEqual([...managed], [9, 9]);
    });
});

describe("S3Helpers — published artifacts are recorded", () => {
    it("publishManagedBytes records the staged artifact", async () => {
        // The record is what puts published essence on the step row without
        // the step-evidence discover=true prefix sweep. Mirrors the Python
        // S3Helpers.published_artifacts contract (snake_case fields — these
        // merge verbatim into the run's artifact records).
        const helpers = makeHelpers(makeTransport());
        await helpers.publishManagedBytes({
            instanceId: "inst-pub",
            name: "proxy.webp",
            body: new Uint8Array([1, 2, 3, 4]),
            contentType: "image/webp",
            destinationUri: MANAGED_URI,
        });

        assert.equal(helpers.publishedArtifacts.length, 1);
        const record = helpers.publishedArtifacts[0];
        assert.equal(record.name, "proxy.webp");
        assert.equal(record.role, "artifact");
        assert.equal(record.s3_uri, helpers.nodeArtifactUri("inst-pub", "proxy.webp"));
        assert.equal(record.content_type, "image/webp");
        assert.equal(record.size_bytes, 4);
    });

    it("copyToManaged alone records nothing (bytes were staged elsewhere)", async () => {
        const helpers = makeHelpers(makeTransport());
        const stagedUri = helpers.nodeArtifactUri("inst-pub", "tile.webp");
        await helpers.putBytes(stagedUri, new Uint8Array([9]), "image/webp");
        await helpers.copyToManaged({ stagedUri, destinationUri: MANAGED_URI });
        assert.equal(helpers.publishedArtifacts.length, 0);
    });
});
