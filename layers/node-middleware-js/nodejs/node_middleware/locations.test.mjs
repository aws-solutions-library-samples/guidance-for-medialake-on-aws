/**
 * Tests for root-addressed Locations (parity with medialake_node_core.locations).
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test locations.test.mjs
 */

import { describe, it } from "node:test";
import assert from "node:assert/strict";

const { StorageRoots, UnknownStorageBucketError, splitS3Uri } = await import("./locations.ts");

describe("StorageRoots", () => {
    const roots = new StorageRoots({
        "managed:derived": "derived",
        "managed:pipeline-data": "data",
        "managed:media-assets": "",
    });

    it("names an object in a managed bucket by root and key", () => {
        assert.deepEqual(roots.location("s3://derived/tenant/t1/a/image.dzi"), {
            rootId: "managed:derived",
            key: "tenant/t1/a/image.dzi",
        });
        assert.deepEqual(roots.location("s3://data/executions/t1/p/e/", { versionId: "v1" }), {
            rootId: "managed:pipeline-data",
            key: "executions/t1/p/e/",
            versionId: "v1",
        });
    });

    it("keeps keys byte for byte", () => {
        assert.equal(roots.location("s3://derived/tenant/t1/a b+c/?#x").key, "tenant/t1/a b+c/?#x");
    });

    it("refuses buckets the platform does not manage", () => {
        assert.throws(() => roots.location("s3://someone-else/k"), UnknownStorageBucketError);
        assert.deepEqual(Object.keys(roots.buckets).sort(), ["managed:derived", "managed:pipeline-data"]);
    });

    it("refuses anything that is not an s3:// URI with a key", () => {
        assert.throws(() => splitS3Uri("https://cdn/x"));
        assert.throws(() => splitS3Uri("s3://bucket-only"));
        assert.throws(() => splitS3Uri("s3://bucket-only/"));
    });

    it("reads the node's buckets from its context or environment", () => {
        process.env.DERIVED_BUCKET = "env-derived";
        delete process.env.PIPELINE_DATA_BUCKET;
        delete process.env.DATA_BUCKET;
        const fromEnv = StorageRoots.fromEnvironment({ dataBucket: "ctx-data" });
        assert.equal(fromEnv.buckets["managed:derived"], "env-derived");
        assert.equal(fromEnv.buckets["managed:pipeline-data"], "ctx-data");
        assert.equal(
            StorageRoots.fromEnvironment({ derivedBucket: "ctx-derived" }).buckets["managed:derived"],
            "ctx-derived",
        );
    });
});
