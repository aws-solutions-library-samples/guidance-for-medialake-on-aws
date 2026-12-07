/**
 * Canonical JSON + digest identity set — conformance (JS side).
 *
 * Asserts byte-equality against the shared cross-runtime vectors at
 * contracts/replay/canonical-json-vectors.json (AR-P2-4) — the Python
 * suite (layers/node-middleware-python/tests/test_canonical_json.py)
 * asserts the same file, so a serializer divergence in either runtime
 * fails the build.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test canonical_json.test.mjs
 */

import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const {
    canonicalJson,
    dropEphemeral,
    sha256Digest,
    resolvedStepConfigDigest,
    declaredInputSetDigest,
    normalizeS3Input,
    normalizeInlineInput,
    readChecksumVerbatim,
    checksumKey,
    stepDigest,
    stepReplayKey,
} = await import("./canonical_json.ts");

const HERE = dirname(fileURLToPath(import.meta.url));
const VECTORS_PATH = join(
    HERE,
    "..",
    "..",
    "..",
    "..",
    "contracts",
    "replay",
    "canonical-json-vectors.json",
);

describe("canonicalJson — serialization rules", () => {
    it("sorts keys at every depth and minifies", () => {
        assert.equal(
            canonicalJson({ b: { z: 1, a: 2 }, a: 0 }),
            '{"a":0,"b":{"a":2,"z":1}}',
        );
    });

    it("omits null/undefined object values, keeps null in arrays", () => {
        assert.equal(canonicalJson({ a: null, b: 1, c: undefined }), '{"b":1}');
        assert.equal(canonicalJson([1, null, "x"]), '[1,null,"x"]');
    });

    it("keeps unicode raw", () => {
        assert.equal(canonicalJson({ k: "café" }), '{"k":"café"}');
    });

    it("uses the ECMAScript number form", () => {
        assert.equal(canonicalJson(1.5e16), "15000000000000000");
        assert.equal(canonicalJson(1e21), "1e+21");
        assert.equal(canonicalJson(1e-7), "1e-7");
        assert.equal(canonicalJson(-0), "0");
    });

    it("rejects NaN/Infinity and non-JSON types", () => {
        assert.throws(() => canonicalJson(NaN), RangeError);
        assert.throws(() => canonicalJson(Infinity), RangeError);
        assert.throws(() => canonicalJson(new Set([1])), TypeError);
    });
});

describe("cross-runtime conformance vectors (AR-P2-4)", () => {
    const doc = JSON.parse(readFileSync(VECTORS_PATH, "utf8"));
    assert.ok(doc.vectors.length > 0, "vectors file must not be empty");

    for (const vector of doc.vectors) {
        it(`serializes '${vector.name}' byte-identically`, () => {
            assert.equal(canonicalJson(vector.input), vector.canonical);
        });
        it(`digests '${vector.name}' identically`, () => {
            assert.equal(sha256Digest(vector.input), vector.sha256);
        });
    }
});

describe("digest identity set", () => {
    it("drops ephemeral fields before hashing", () => {
        const base = { a: 1 };
        const noisy = { a: 1, correlation_id: "c", retryCount: 3 };
        assert.equal(resolvedStepConfigDigest(base), resolvedStepConfigDigest(noisy));
        assert.deepEqual(dropEphemeral({ outer: { traceId: "t", keep: 1 } }), {
            outer: { keep: 1 },
        });
    });

    it("declaredInputSetDigest is input-order independent", () => {
        const s3 = normalizeS3Input({
            role: "source_video",
            s3Uri: "s3://b/k.mov",
            checksum: { algorithm: "CRC64NVME", value: "v1" },
            contentType: "video/quicktime",
        });
        const inline = normalizeInlineInput({ role: "overlay", value: { text: "hi" } });
        assert.equal(declaredInputSetDigest([s3, inline]), declaredInputSetDigest([inline, s3]));
    });

    it("reads CRC64NVME verbatim and derives the GSI1-form key", () => {
        const checksum = readChecksumVerbatim({
            checksum: { algorithm: "CRC64NVME", value: "AbC/12==" },
        });
        assert.deepEqual(checksum, { algorithm: "CRC64NVME", value: "AbC/12==" });
        assert.equal(checksumKey(checksum), "CRC64NVME:AbC/12==");
        assert.equal(readChecksumVerbatim({}), null);
    });

    it("stepDigest changes when the code package digest changes", () => {
        const base = {
            stepName: "proxy-transcode",
            nodeId: "proxy-transcode",
            nodeVersion: "v4.0.0",
            runtime: "python3.13",
            handlerIdentity: "handler.execute",
        };
        assert.notEqual(
            stepDigest({ ...base, codePackageDigest: "sha256:aaa" }),
            stepDigest({ ...base, codePackageDigest: "sha256:bbb" }),
        );
    });

    it("stepReplayKey is sensitive to every component", () => {
        const base = {
            tenantId: "t1",
            environmentId: "prod",
            assetId: "asset-1",
            assetChecksum: "CRC64NVME:abc",
            pipelineDigest: "sha256:p",
            stepName: "s",
            stepDigest: "sha256:sd",
            resolvedStepConfigDigest: "sha256:cfg",
            declaredInputSetDigest: "sha256:in",
            allowReuse: true,
        };
        const baseline = stepReplayKey(base);
        for (const [field, value] of Object.entries({
            tenantId: "t2",
            environmentId: "dev",
            assetId: "asset-2",
            assetChecksum: "CRC64NVME:xyz",
            pipelineDigest: "sha256:q",
            stepName: "s2",
            stepDigest: "sha256:sd2",
            resolvedStepConfigDigest: "sha256:cfg2",
            declaredInputSetDigest: "sha256:in2",
            allowReuse: false,
        })) {
            assert.notEqual(stepReplayKey({ ...base, [field]: value }), baseline, field);
        }
    });
});
