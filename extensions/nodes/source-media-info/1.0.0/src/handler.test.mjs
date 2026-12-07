/**
 * Tests for source-media-info the promote step, subject resolution and the
 * shared technical shape.
 *
 * Uses Node.js built-in node:test (Node 24).  Run with:
 *   node --experimental-vm-modules --test src/handler.test.mjs
 *
 * The handler.ts exports are consumed via the compiled handler.js (CommonJS).
 * We compile on the fly before running by calling tsc from the test setup
 * (see bottom of this file).  In CI the bundle step does this; locally we
 * compile inline.
 *
 * Unit-testable functions (pure / injectable accessor):
 *   - parseConfig             — config parsing including promoteSourceOriginal
 *   - promoteWithAccessor     — DI wrapper: resolve + reclassify via accessor
 *   - resolveAssetIdentity    — extracts asset_id / tenant_id from input
 *   - buildTechnicalInfo      — tech-info shaping (smoke)
 */

import { describe, it, before } from "node:test";
import assert from "node:assert/strict";
import { execSync } from "node:child_process";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";
import fs from "node:fs";

// ---------------------------------------------------------------------------
// Build handler.js from handler.ts before importing
// ---------------------------------------------------------------------------

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const srcDir = __dirname; // handler.test.mjs is inside src/

before(() => {
    // Bundle handler.ts → handler.js (CJS) via esbuild.
    // esbuild handles .ts extension imports natively (e.g. the layer's
    // `import { signedFetch } from "./http.ts"` chain) and bundles the
    // shared AssetAccessor from the layer source (Path B: no runtime layer).
    // The signing deps (@smithy/*, @aws-crypto/*) are dynamically imported
    // inside signedFetch and safely absent in tests — the unsigned fallback
    // in http.ts fires instead.
    // Signing deps are dynamically imported inside http.ts; mark them external
    // so esbuild doesn't try to resolve them at bundle time. The http.ts
    // unsigned fallback fires when they're absent (test environment).
    execSync(
        "./node_modules/.bin/esbuild handler.ts" +
        " --bundle --platform=node --target=node24 --format=cjs" +
        " --external:sharp --external:mediainfo.js" +
        " --external:@aws-sdk/client-s3 --external:@aws-sdk/client-eventbridge" +
        // Lazily imported by the middleware only when a node uses {{secrets.*}},
        // credentials or replay; absent here, as in the other tests.
        " --external:@aws-sdk/client-secrets-manager --external:@aws-sdk/client-dynamodb" +
        " --external:@aws-sdk/lib-dynamodb" +
        " --external:@smithy/signature-v4 --external:@smithy/protocol-http" +
        " --external:@aws-crypto/sha256-js --external:@aws-sdk/credential-provider-node" +
        " --outfile=handler.js",
        {
            cwd: srcDir,
            stdio: "pipe",
        },
    );
});

// ---------------------------------------------------------------------------
// Lazy-require helpers (after compilation)
// ---------------------------------------------------------------------------

const req = createRequire(import.meta.url);

function loadHandler() {
    // Invalidate cache so each test suite gets a fresh module.
    const handlerPath = path.join(srcDir, "handler.js");
    delete req.cache[handlerPath];
    return req(handlerPath);
}

// ---------------------------------------------------------------------------
// parseConfig — promoteSourceOriginal field
// ---------------------------------------------------------------------------

describe("parseConfig — promoteSourceOriginal", () => {
    it("defaults to true when not set", () => {
        const { parseConfig } = loadHandler();
        const cfg = parseConfig({});
        assert.equal(cfg.promoteSourceOriginal, true);
    });

    it("reads promote_source_original=false", () => {
        const { parseConfig } = loadHandler();
        const cfg = parseConfig({ promote_source_original: false });
        assert.equal(cfg.promoteSourceOriginal, false);
    });

    it("reads promote_source_original=true explicitly", () => {
        const { parseConfig } = loadHandler();
        const cfg = parseConfig({ promote_source_original: true });
        assert.equal(cfg.promoteSourceOriginal, true);
    });

    it("parses string 'false' as false", () => {
        const { parseConfig } = loadHandler();
        const cfg = parseConfig({ promote_source_original: "false" });
        assert.equal(cfg.promoteSourceOriginal, false);
    });
});

// ---------------------------------------------------------------------------
// promoteWithAccessor — DI-injected AssetAccessor
// ---------------------------------------------------------------------------

describe("promoteWithAccessor", () => {
    // The accessor surface is `resolveSubject(assetId, {accepts})` returning a
    // subject, with refusals raised as TYPED errors. The retired
    // `resolve(assetId, {purpose})` + `availability: "pending"` shape collapsed
    // "still transcoding", "archived", "not allowed", "no such representation" and
    // "several tracks" into one indistinguishable value — see the note at the top
    // of the layer's assets.ts.
    const subjectWith = (representationId) => ({
        assetId: "a",
        representationId,
        purpose: "source/original",
        purposeRequested: ["source/original"],
        structure: "single_file",
        components: [],
        primaryComponentId: "comp-1",
        primary: () => ({ componentId: "comp-1", role: "media", uri: "s3://b/k" }),
        component: () => ({ componentId: "comp-1", role: "media", uri: "s3://b/k" }),
        byRole: () => [],
        url: async () => null,
    });

    it("resolves source/original and reclassifies with the probed technical", async () => {
        const { promoteWithAccessor } = loadHandler();

        const reclassifyCalls = [];
        let resolveOpts = null;
        const fakeAccessor = {
            resolveSubject: async (assetId, opts) => {
                resolveOpts = opts;
                assert.equal(assetId, "asset-aaa");
                return subjectWith("rep-src-001");
            },
            reclassifyRepresentation: async (opts) => {
                reclassifyCalls.push(opts);
                return { assetId: opts.assetId, representationId: opts.representationId };
            },
        };

        const technical = {
            format: "MP4",
            duration_seconds: 120.5,
            video: [{ width: 1920, height: 1080 }],
        };
        const promoted = await promoteWithAccessor(fakeAccessor, "asset-aaa", technical);

        assert.equal(promoted, true);
        // Asked by registry-spelled purpose, not the retired flat `source_original`.
        assert.deepEqual(resolveOpts.accepts, ["source/original"]);
        assert.equal(reclassifyCalls.length, 1);
        assert.equal(reclassifyCalls[0].assetId, "asset-aaa");
        assert.equal(reclassifyCalls[0].representationId, "rep-src-001");
        assert.deepEqual(reclassifyCalls[0].addPurposes, ["source/original"]);
        assert.deepEqual(reclassifyCalls[0].technical, technical);
    });

    it("skips reclassify when the subject has no representationId", async () => {
        const { promoteWithAccessor } = loadHandler();

        const reclassifyCalls = [];
        const fakeAccessor = {
            resolveSubject: async () => subjectWith(null),
            reclassifyRepresentation: async (opts) => {
                reclassifyCalls.push(opts);
                return {};
            },
        };

        const promoted = await promoteWithAccessor(fakeAccessor, "asset-ccc", {});

        assert.equal(promoted, false);
        assert.equal(reclassifyCalls.length, 0);
    });

    it("returns false (best-effort) when the subject cannot be resolved", async () => {
        const { promoteWithAccessor } = loadHandler();

        const refusal = new Error("nothing matched source/original");
        refusal.name = "SubjectUnresolved";
        const fakeAccessor = {
            resolveSubject: async () => {
                throw refusal;
            },
            reclassifyRepresentation: async () => {
                throw new Error("should not be called");
            },
        };

        // Best-effort by design: the probe OUTPUT is written either way, so a
        // refusal here must not fail the node.
        const promoted = await promoteWithAccessor(fakeAccessor, "asset-ddd", {});
        assert.equal(promoted, false);
    });

    it("returns false (best-effort) when the subject's bytes are archived", async () => {
        const { promoteWithAccessor } = loadHandler();

        const archived = new Error("bytes are in cold storage");
        archived.name = "SubjectArchived";
        const fakeAccessor = {
            resolveSubject: async () => {
                throw archived;
            },
            reclassifyRepresentation: async () => {
                throw new Error("should not be called");
            },
        };

        const promoted = await promoteWithAccessor(fakeAccessor, "asset-arch", {});
        assert.equal(promoted, false);
    });

    it("returns false (best-effort) when reclassify throws PurposeForbidden", async () => {
        const { promoteWithAccessor } = loadHandler();

        const fakeAccessor = {
            resolveSubject: async () => subjectWith("rep-xxx"),
            reclassifyRepresentation: async () => {
                const err = new Error("purpose forbidden");
                err.name = "PurposeForbidden";
                throw err;
            },
        };

        const promoted = await promoteWithAccessor(fakeAccessor, "asset-eee", {});
        assert.equal(promoted, false);
    });

    it("returns false (best-effort) when reclassify throws any error", async () => {
        const { promoteWithAccessor } = loadHandler();

        const fakeAccessor = {
            resolveSubject: async () => subjectWith("rep-yyy"),
            reclassifyRepresentation: async () => {
                throw new Error("Service unavailable");
            },
        };

        const promoted = await promoteWithAccessor(fakeAccessor, "asset-fff", { video: [] });
        assert.equal(promoted, false);
    });
});

// ---------------------------------------------------------------------------
// resolveAssetIdentity — existing function, unchanged behaviour
// ---------------------------------------------------------------------------

describe("resolveAssetIdentity — existing behaviour preserved", () => {
    it("picks up asset_id from detail.asset_id", () => {
        const { resolveAssetIdentity } = loadHandler();
        const input = {
            data: { detail: { asset_id: "asset-xyz", tenant_id: "t-001" } },
            source_instance_id: "trigger",
            source_handle: "",
            artifacts: {},
        };
        const ctx = { tenant_id: "t-ctx", pipeline_id: "", execution_id: "", node_id: "", instance_id: "", version: "", config: {}, data_bucket: "", execution_prefix: "" };

        const id = resolveAssetIdentity(input, ctx);
        assert.equal(id.assetId, "asset-xyz");
        assert.equal(id.tenantId, "t-001");
    });

    it("falls back to context tenant_id when not in payload", () => {
        const { resolveAssetIdentity } = loadHandler();
        const input = { data: {}, source_instance_id: "trigger", source_handle: "", artifacts: {} };
        const ctx = { tenant_id: "t-fallback", pipeline_id: "", execution_id: "", node_id: "", instance_id: "", version: "", config: {}, data_bucket: "", execution_prefix: "" };

        const id = resolveAssetIdentity(input, ctx);
        assert.equal(id.assetId, null);
        assert.equal(id.tenantId, "t-fallback");
    });
});

// ---------------------------------------------------------------------------
// Integration: promote skipped when ASSET_SERVICE_URL not set
// (tests the conditional guard in handler() without running the full probe)
// ---------------------------------------------------------------------------

describe("parseConfig — promote_source_original opt-out", () => {
    it("promoteSourceOriginal=false skips the promote step (no env var needed)", () => {
        const { parseConfig } = loadHandler();
        const cfg = parseConfig({ promote_source_original: false });
        // The handler checks: config.promoteSourceOriginal && assetServiceUrl && ...
        // When false, the block is skipped entirely. We verify config parsing only.
        assert.equal(cfg.promoteSourceOriginal, false);
    });
});


// ---------------------------------------------------------------------------
// Source resolution — by REFERENCE, never by guessing a location
// ---------------------------------------------------------------------------
//
// `resolveSourceUri` used to fall through four strategies: config, then whatever
// location-shaped field the upstream payload happened to carry, then a FABRICATED
// key `s3://$CONTENT_BUCKET/tenants/{tenant}/assets/{assetId}` — which is not
// where any asset's bytes live. The connector's ObjectIngested envelope carries no
// location field (deliberately — it is a reference), so every connector-triggered
// audio and video run fell through to the fabricated key and died on an S3 404
// (`NotFound: UnknownError`, naming neither the bucket nor the reason). Nothing
// covered this function, which is why the guess was never questioned.

describe("resolveSourceUri — configured override only", () => {
    it("returns the configured s3:// URI", () => {
        const { resolveSourceUri, parseConfig } = loadHandler();
        const cfg = parseConfig({ source_uri: "s3://explicit-bucket/explicit/key.mp4" });
        assert.equal(resolveSourceUri(cfg), "s3://explicit-bucket/explicit/key.mp4");
    });

    it("returns null when no source_uri is configured, so the subject is used", () => {
        const { resolveSourceUri, parseConfig } = loadHandler();
        assert.equal(resolveSourceUri(parseConfig({})), null);
    });

    it("rejects a configured non-s3 URI instead of passing it to S3", () => {
        const { resolveSourceUri, parseConfig } = loadHandler();
        const cfg = parseConfig({ source_uri: "https://example.com/clip.mp4" });
        assert.throws(() => resolveSourceUri(cfg), /must be an s3:\/\/ URI/);
    });

    it("does NOT derive a URI from a CONTENT_BUCKET + asset id guess", () => {
        const { resolveSourceUri, parseConfig } = loadHandler();
        const previous = process.env.CONTENT_BUCKET;
        process.env.CONTENT_BUCKET = "some-content-bucket";
        try {
            // The fabricated fallback is gone: with no config there is no URI, and
            // the caller must resolve the subject.
            assert.equal(resolveSourceUri(parseConfig({})), null);
        } finally {
            if (previous === undefined) delete process.env.CONTENT_BUCKET;
            else process.env.CONTENT_BUCKET = previous;
        }
    });
});

describe("resolveSubjectSources — asks the Asset Service for every component", () => {
    const fakeSubject = (components) => ({
        assetId: "a-1",
        representationId: "rep-1",
        purpose: "source/original",
        purposeRequested: ["source/original"],
        structure: components.length > 1 ? "multi_file" : "single_file",
        components,
        primaryComponentId: components[0]?.componentId ?? null,
        primary: () => components[0],
        component: () => components[0],
        byRole: () => [],
        url: async () => null,
    });

    it("returns each component's S3 URI and id, in order", async () => {
        const { resolveSubjectSources } = loadHandler();
        const accessor = {
            resolveSubject: async () =>
                fakeSubject([
                    { componentId: "comp-0000000a", role: "video", uri: "s3://b/v.mxf" },
                    { componentId: "comp-0000000b", role: "audio.1", uri: "s3://b/a1.mxf" },
                    { componentId: "comp-0000000c", role: "audio.2", uri: null },
                ]),
        };
        assert.deepEqual((await resolveSubjectSources(accessor, "a-1")).files, [
            { uri: "s3://b/v.mxf", componentId: "comp-0000000a" },
            { uri: "s3://b/a1.mxf", componentId: "comp-0000000b" },
        ]);
    });

    it("asks for source/original with every component", async () => {
        const { resolveSubjectSources, SOURCE_ACCEPTS } = loadHandler();
        let seen = null;
        const accessor = {
            resolveSubject: async (assetId, opts) => {
                seen = { assetId, opts };
                return fakeSubject([{ componentId: "comp-00000001", role: "media", uri: "s3://b/k" }]);
            },
        };
        await resolveSubjectSources(accessor, "a-42");
        assert.equal(seen.assetId, "a-42");
        assert.deepEqual(seen.opts.accepts, ["source/original"]);
        assert.equal(seen.opts.components, "all");
        assert.deepEqual([...SOURCE_ACCEPTS], ["source/original"]);
    });

    it("probes at most 24 components", async () => {
        const { resolveSubjectSources, MAX_COMPONENTS } = loadHandler();
        const many = Array.from({ length: 30 }, (_, i) => ({
            componentId: `comp-${String(i).padStart(8, "0")}`,
            role: `audio.${i}`,
            uri: `s3://b/${i}.wav`,
        }));
        const { files } = await resolveSubjectSources({ resolveSubject: async () => fakeSubject(many) }, "a-1");
        assert.equal(MAX_COMPONENTS, 24);
        assert.equal(files.length, 24);
    });

    it("fails clearly when no component reports an S3 URI", async () => {
        const { resolveSubjectSources } = loadHandler();
        const accessor = {
            resolveSubject: async () => fakeSubject([{ componentId: "comp-1", role: "media", uri: null }]),
        };
        await assert.rejects(() => resolveSubjectSources(accessor, "a-1"), /no bytes to probe/);
    });

    it("propagates a resolve refusal rather than falling back to a guess", async () => {
        const { resolveSubjectSources } = loadHandler();
        const refusal = new Error("nothing matched");
        refusal.name = "SubjectUnresolved";
        const accessor = {
            resolveSubject: async () => {
                throw refusal;
            },
        };
        await assert.rejects(() => resolveSubjectSources(accessor, "a-1"), {
            name: "SubjectUnresolved",
        });
    });
});

// ---------------------------------------------------------------------------
// The shared technical shape, from recorded MediaInfo output
// ---------------------------------------------------------------------------

const fixture = (name) =>
    JSON.parse(fs.readFileSync(path.join(srcDir, "..", "tests", "fixtures", name), "utf-8"));
const stats = { bytesRead: 1024, requestCount: 1, truncated: false };
const probe = (result, componentId, sourceUri = "s3://b/file") => ({
    result,
    sourceUri,
    fileSize: 1000,
    stats,
    componentId,
});

describe("buildTechnicalInfo — MP4 with stereo, 5.1 and subtitles", () => {
    it("video is one object with the shared fields", () => {
        const { buildTechnicalInfo } = loadHandler();
        const info = buildTechnicalInfo([probe(fixture("mp4_stereo_51_subtitles.json"), "comp-0000000a")], {
            includeRaw: false,
        });
        assert.ok(!Array.isArray(info.video));
        assert.equal(info.video.codec, "video/h264");
        assert.deepEqual(info.video.frame_rate_rational, { numerator: 25, denominator: 1 });
        assert.equal(info.video.max_bit_rate, 18000000);
        assert.equal(info.video.transfer_characteristics, "BT.709");
        assert.equal(info.video.track_id, "1");
        assert.equal(info.video.stream_order, 0);
        assert.equal(info.video.component_id, "comp-0000000a");
        assert.equal(info.general.avg_bit_rate, 13981013);
        assert.equal(info.general.max_bit_rate, 20000000);
        assert.equal(info.general.video_track_count, 1);
    });

    it("audio carries codec, default and declared channel detail only", () => {
        const { buildTechnicalInfo } = loadHandler();
        const info = buildTechnicalInfo([probe(fixture("mp4_stereo_51_subtitles.json"), "comp-0000000a")], {
            includeRaw: false,
        });
        const [stereo, surround] = info.audio;
        assert.equal(stereo.codec, "audio/aac");
        assert.equal(stereo.default, true);
        // Positions from the layout; "Stereo" is not a declared content, so none is set.
        assert.deepEqual(stereo.channels_detail, [
            { index: 0, position: "L", content_source: "declared" },
            { index: 1, position: "R", content_source: "declared" },
        ]);
        assert.equal(surround.codec, "audio/eac3");
        assert.equal(surround.default, false);
        assert.equal(surround.channels_detail.length, 6);
        // A centre channel is never dialogue by position; the track title declares a mix.
        assert.ok(surround.channels_detail.every((c) => c.content === "mix" && c.label === "Full Mix"));
        assert.equal(surround.channels_detail[2].position, "C");
        const [subtitle] = info.text;
        assert.equal(subtitle.codec, "text/tx3g");
        assert.equal(subtitle.track_id, "4");
    });
});

describe("buildTechnicalInfo — multi-component MXF (one video, four mono audio files)", () => {
    it("video from the first component, audio concatenated, each naming its component", () => {
        const { buildTechnicalInfo } = loadHandler();
        const { video, audio } = fixture("mxf_one_video_four_mono_audio.json");
        const probes = [
            probe(video, "comp-00000000", "s3://b/v.mxf"),
            ...audio.map((a, i) => probe(a, `comp-0000000${i + 1}`, `s3://b/a${i}.mxf`)),
        ];
        const info = buildTechnicalInfo(probes, { includeRaw: false });
        assert.equal(info.video.codec, "video/dnxhd");
        assert.equal(info.video.component_id, "comp-00000000");
        assert.deepEqual(
            info.audio.map((a) => [a.component_id, a.codec, a.channels_detail[0].content]),
            [
                ["comp-00000001", "audio/pcm", "dialogue"],
                ["comp-00000002", "audio/pcm", "music"],
                ["comp-00000003", "audio/pcm", "effects"],
                ["comp-00000004", "audio/pcm", "commentary"],
            ],
        );
        assert.equal(info.general.video_track_count, 1);
        assert.equal(info.general.audio_track_count, 4);
        assert.equal(info.components_probed, 5);
        assert.equal(info.file_size_bytes, 5000);
        assert.equal(info.source_uri, "s3://b/v.mxf");
    });
});

describe("buildTechnicalInfo — MPEG-TS", () => {
    it("reads codecs, a 1001 rate and leaves undeclared content unset", () => {
        const { buildTechnicalInfo } = loadHandler();
        const info = buildTechnicalInfo([probe(fixture("mpegts_hevc.json"))], { includeRaw: false });
        assert.equal(info.video.codec, "video/h265");
        assert.deepEqual(info.video.frame_rate_rational, { numerator: 60000, denominator: 1001 });
        // "0-0" is not a plain integer: no stream_order (A4).
        assert.equal(info.video.stream_order, undefined);
        assert.equal(info.video.component_id, undefined);
        const [mpeg, dolbyE] = info.audio;
        assert.equal(mpeg.codec, "audio/mpeg");
        // "English" is not a language tag the shape accepts: dropped, not invented.
        assert.equal(mpeg.language, undefined);
        assert.equal(dolbyE.codec, "x-mediainfo/dolby-e");
        // "dialogue stem" is not an exact declared name: nothing is set.
        assert.equal(dolbyE.channels_detail, undefined);
    });
});

describe("codecOf and declaredContent", () => {
    it("maps the codec table and falls back to x-mediainfo", () => {
        const { codecOf } = loadHandler();
        assert.equal(codecOf("ProRes"), "video/prores");
        assert.equal(codecOf("VC-3"), "video/dnxhd");
        assert.equal(codecOf("WebVTT"), "text/vtt");
        assert.equal(codecOf("TTML"), "application/ttml+xml");
        assert.equal(codecOf("Some New Codec"), "x-mediainfo/some-new-codec");
        assert.equal(codecOf(undefined), undefined);
    });

    it("matches declared names exactly, case-insensitively", () => {
        const { declaredContent } = loadHandler();
        assert.equal(declaredContent("  Dialogue "), "dialogue");
        assert.equal(declaredContent("AD"), "description");
        assert.equal(declaredContent("Full  Mix"), "mix");
        assert.equal(declaredContent("Dialogue stem"), undefined);
        assert.equal(declaredContent("C"), undefined);
    });
});

describe("promoteWithAccessor — a refused promote is logged", () => {
    it("warns naming the asset, the representation and the error", async () => {
        const { promoteWithAccessor } = loadHandler();
        const warnings = [];
        const accessor = {
            resolveSubject: async () => ({ representationId: "rep-9" }),
            reclassifyRepresentation: async () => {
                const err = new Error("video is one object");
                err.name = "ValidationError";
                throw err;
            },
        };
        const ok = await promoteWithAccessor(accessor, "a-1", {}, {
            warn: (message, extra) => warnings.push({ message, extra }),
        });
        assert.equal(ok, false);
        assert.equal(warnings.length, 1);
        assert.deepEqual(warnings[0].extra, {
            asset_id: "a-1",
            representation_id: "rep-9",
            error: "ValidationError: video is one object",
        });
    });
});

// ---------------------------------------------------------------------------
// An asset whose upload is still in progress (S3 GetPart) — an asset whose upload is still in progress (S3 GetPart)
// ---------------------------------------------------------------------------

describe("resolveSubjectSources — receiving locations", () => {
    const subjectAt = (component) => ({
        assetId: "a-1",
        representationId: "rep-1",
        purpose: "source/original",
        purposeRequested: ["source/original"],
        structure: "single_file",
        components: [{ componentId: "comp-1", role: "media", ...component }],
        primaryComponentId: "comp-1",
        primary: () => ({ componentId: "comp-1", role: "media", ...component }),
        component: () => ({ componentId: "comp-1", role: "media", ...component }),
        byRole: () => [],
        url: async () => null,
    });

    it("asks for receiving locations to be resolvable", async () => {
        const { resolveSubjectSources } = loadHandler();
        let seen = null;
        const accessor = {
            resolveSubject: async (_id, opts) => {
                seen = opts;
                return subjectAt({ uri: "s3://b/k", storageStatus: "available" });
            },
        };
        const source = await resolveSubjectSources(accessor, "a-1");
        assert.deepEqual(seen.constraints, { allowReceiving: true });
        assert.deepEqual(source, {
            files: [{ uri: "s3://b/k", componentId: "comp-1" }],
            uploadId: null,
        });
    });

    it("returns the upload id of a receiving location", async () => {
        const { resolveSubjectSources } = loadHandler();
        const accessor = {
            resolveSubject: async () =>
                subjectAt({ uri: "s3://b/k.mp4", storageStatus: "receiving", uploadId: "up-1" }),
        };
        assert.deepEqual(await resolveSubjectSources(accessor, "a-1"), {
            files: [{ uri: "s3://b/k.mp4", componentId: "comp-1" }],
            uploadId: "up-1",
        });
    });

    it("refuses a receiving location with no upload id", async () => {
        const { resolveSubjectSources } = loadHandler();
        const accessor = {
            resolveSubject: async () => subjectAt({ uri: "s3://b/k", storageStatus: "receiving" }),
        };
        await assert.rejects(() => resolveSubjectSources(accessor, "a-1"), /no upload id/);
    });
});

describe("getPartQuery — GetObject rewritten as S3 GetPart", () => {
    it("adds part, uploadId and partNumber and drops x-id", () => {
        const { getPartQuery } = loadHandler();
        const q = getPartQuery({ "x-id": "GetObject" }, "up/1+x", 1);
        assert.deepEqual(q, { part: "", uploadId: "up/1+x", partNumber: "1" });
    });

    it("keeps unrelated query parameters", () => {
        const { getPartQuery } = loadHandler();
        const q = getPartQuery({ versionId: "v" }, "u", 2);
        assert.equal(q.versionId, "v");
        assert.equal(q.partNumber, "2");
    });
});

describe("makeRangedReader — injected fetcher (GetPart path)", () => {
    it("reads through the fetcher and stops at the part's size", async () => {
        const { makeRangedReader, parseConfig } = loadHandler();
        const calls = [];
        const fetcher = async (start, end) => {
            calls.push([start, end]);
            return new Uint8Array(end - start + 1);
        };
        const reader = makeRangedReader("b", "k", 1000, parseConfig({}), fetcher);
        const first = await reader.readChunk(600, 0);
        const second = await reader.readChunk(600, 600);
        const past = await reader.readChunk(10, 1000);
        assert.equal(first.length, 600);
        assert.equal(second.length, 400);
        assert.equal(past.length, 0);
        assert.deepEqual(calls, [
            [0, 599],
            [600, 999],
        ]);
    });
});
