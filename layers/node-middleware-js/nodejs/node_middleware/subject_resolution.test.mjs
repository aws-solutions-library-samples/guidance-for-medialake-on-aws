/**
 * Declared-subject resolution, `{{subject.*}}` and `{{assets.*}}` in the JS
 * middleware — peers of the Python decorator's subject resolution, `subject_refs.py` and
 * `asset_preflight.py`. Before this the JS runtime left `ctx.subject` null and
 * passed both reference kinds through as literal strings.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test subject_resolution.test.mjs
 */

import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { installHarness, makeEvent, uriFor, INSTANCE_ID } from "./harness.mjs";

const { nodeHandler } = await import("./index.ts");
const subjectRefs = await import("./subject_refs.ts");
const assetPreflight = await import("./asset_preflight.ts");

const NODE_PREFIX = `nodes/${INSTANCE_ID}/`;
const PY_CORE = fileURLToPath(new URL("../../../node-middleware-python/python/medialake_node_core/", import.meta.url));

/** A stub Asset Service on globalThis.fetch: subject resolve + batch resolve. */
function stubAssetService({ subjectStatus = 200, decision = "resolved", batch } = {}) {
    const calls = [];
    const original = globalThis.fetch;
    globalThis.fetch = async (url, init) => {
        const body = init?.body ? JSON.parse(init.body) : undefined;
        calls.push({ url: String(url), body });
        if (String(url).endsWith("/v1/assets/resolve")) {
            return new Response(JSON.stringify(batch ?? { data: { results: [] } }), { status: 200 });
        }
        if (subjectStatus !== 200) {
            return new Response(JSON.stringify({ error: { code: "x" } }), { status: subjectStatus });
        }
        return new Response(
            JSON.stringify({
                data: {
                    decision,
                    representationId: "rep-1",
                    purpose: "proxy/viewing",
                    structure: "single",
                    primaryComponentId: "c1",
                    components: [
                        { component_id: "c1", role: "video", location: { uri: "s3://b/v.mp4", signed_url: body?.sign ? "https://signed/v.mp4" : null } },
                        { component_id: "c2", role: "audio.dialogue", location: { uri: "s3://b/a.wav" } },
                    ],
                },
            }),
            { status: 200 },
        );
    };
    return { calls, restore: () => (globalThis.fetch = original) };
}

let h;
let savedUrl;
beforeEach(() => {
    h = installHarness();
    savedUrl = process.env.ASSET_SERVICE_URL;
    process.env.ASSET_SERVICE_URL = "https://assets.example";
});
afterEach(() => {
    h.restore();
    if (savedUrl === undefined) delete process.env.ASSET_SERVICE_URL;
    else process.env.ASSET_SERVICE_URL = savedUrl;
});

const subjectEvent = (extra = {}) =>
    makeEvent({
        consumes: { subject: "required", accepts: ["proxy/viewing"] },
        subject_assets: [{ assetId: "asset-1" }],
        ...extra,
    });

describe("declared subject", () => {
    it("a required subject reaches the handler resolved, and is recorded as consumed", async () => {
        const svc = stubAssetService();
        try {
            let seen;
            const handler = nodeHandler(async (ctx) => {
                seen = ctx.subject;
                return {};
            });
            await handler(subjectEvent());
            assert.equal(seen.representationId, "rep-1");
            assert.equal(seen.primary().uri, "s3://b/v.mp4");
            const completed = h.detailOf("NodeRunCompleted");
            assert.deepEqual(completed.consumed, [
                { kind: "representation", id: "rep-1", asset_id: "asset-1", purpose: "proxy/viewing" },
            ]);
        } finally {
            svc.restore();
        }
    });

    it("an empty purpose is omitted from the consumed ref (Python parity)", async () => {
        const original = globalThis.fetch;
        globalThis.fetch = async () =>
            new Response(
                JSON.stringify({
                    data: {
                        decision: "resolved",
                        representationId: "rep-2",
                        purpose: "",
                        structure: "single",
                        primaryComponentId: "c1",
                        components: [{ component_id: "c1", role: "video", location: { uri: "s3://b/v.mp4" } }],
                    },
                }),
                { status: 200 },
            );
        try {
            await nodeHandler(async () => ({}))(subjectEvent());
            assert.deepEqual(h.detailOf("NodeRunCompleted").consumed, [
                { kind: "representation", id: "rep-2", asset_id: "asset-1" },
            ]);
        } finally {
            globalThis.fetch = original;
        }
    });

    it("no subject on the run fails a required node, permanently, with error.json", async () => {
        const handler = nodeHandler(async () => assert.fail("must not run"));
        await assert.rejects(
            handler(makeEvent({ consumes: { subject: "required", accepts: ["proxy"] } })),
            (err) => err.name === "NodePermanentError" && /no subject asset/.test(err.message),
        );
        assert.equal(h.written()[uriFor(`${NODE_PREFIX}error.json`)].value.context.original_error, "SubjectResolutionError");
    });

    it("more than one subject is refused rather than processing the first", async () => {
        const handler = nodeHandler(async () => assert.fail("must not run"));
        await assert.rejects(
            handler(subjectEvent({ subject_assets: [{ assetId: "a" }, { assetId: "b" }] })),
            /consumes ONE subject/,
        );
    });

    it("an Asset Service 5xx under subject resolution stays retryable", async () => {
        const svc = stubAssetService({ subjectStatus: 503 });
        try {
            const handler = nodeHandler(async () => assert.fail("must not run"));
            await assert.rejects(handler(subjectEvent()), (err) => err.name === "NodeTransientError");
        } finally {
            svc.restore();
        }
    });

    it("a refused optional subject yields null and the node runs", async () => {
        const svc = stubAssetService({ decision: "unresolved" });
        try {
            let seen = "unset";
            const handler = nodeHandler(async (ctx) => {
                seen = ctx.subject;
                return {};
            });
            await handler(subjectEvent({ consumes: { subject: "optional", accepts: ["proxy"] } }));
            assert.equal(seen, null);
        } finally {
            svc.restore();
        }
    });

    it("consumes.subject none (or absent) resolves nothing", async () => {
        const svc = stubAssetService();
        try {
            await nodeHandler(async () => ({}))(makeEvent({ subject_assets: [{ assetId: "a" }] }));
            assert.equal(svc.calls.length, 0);
        } finally {
            svc.restore();
        }
    });
});

describe("pinned source version", () => {
    const pinned = (consumes = {}) =>
        makeEvent({
            consumes: { subject: "required", accepts: ["proxy/viewing"], ...consumes },
            subject_assets: [
                {
                    kind: "asset",
                    assetId: "asset-1",
                    metadata: { representation: { representationId: "rep-src", versionId: "v2" } },
                },
            ],
        });

    it("the pin reaches resolve and the accessor", async () => {
        const svc = stubAssetService();
        try {
            let seen;
            const handler = nodeHandler(async (ctx) => {
                seen = { subject: ctx.subject.sourcePin, accessor: ctx.assets.sourcePin };
                return {};
            });
            await handler(pinned());
            const resolve = svc.calls.find((c) => c.url.endsWith("/v1/assets/asset-1/resolve"));
            assert.deepEqual(resolve.body.constraints, {
                sourcePin: { representationId: "rep-src", versionId: "v2" },
            });
            assert.deepEqual(seen.subject, { representationId: "rep-src", versionId: "v2" });
            assert.deepEqual(seen.accessor, { representationId: "rep-src", versionId: "v2" });
        } finally {
            svc.restore();
        }
    });

    it("consumes.pin false opts out", async () => {
        const svc = stubAssetService();
        try {
            await nodeHandler(async () => ({}))(pinned({ pin: false }));
            const resolve = svc.calls.find((c) => c.url.endsWith("/v1/assets/asset-1/resolve"));
            assert.equal(resolve.body.constraints, undefined);
        } finally {
            svc.restore();
        }
    });
});

describe("an undeclared node still reads the pinned version", () => {
    const pinnedRun = (consumes) =>
        makeEvent({
            ...(consumes ? { consumes } : {}),
            subject_assets: [
                {
                    kind: "asset",
                    assetId: "asset-1",
                    metadata: { representation: { representationId: "rep-src", versionId: "v1" } },
                },
            ],
        });

    it("its own resolve of the subject carries the run pin", async () => {
        const svc = stubAssetService();
        try {
            await nodeHandler(async (ctx) => {
                await ctx.assets.resolveSubject("asset-1", { accepts: ["source/original"] });
                return {};
            })(pinnedRun());
            const resolve = svc.calls.find((c) => c.url.endsWith("/v1/assets/asset-1/resolve"));
            assert.deepEqual(resolve.body.constraints, {
                sourcePin: { representationId: "rep-src", versionId: "v1" },
            });
        } finally {
            svc.restore();
        }
    });

    it("an exact version the node asks for wins, and another asset is not pinned", async () => {
        const svc = stubAssetService();
        try {
            const exact = { representationId: "rep-src", representationVersionId: "v9" };
            await nodeHandler(async (ctx) => {
                await ctx.assets.resolveSubject("asset-1", { accepts: ["x"], constraints: exact });
                await ctx.assets.resolveSubject("asset-2", { accepts: ["x"] });
                return {};
            })(pinnedRun());
            const one = svc.calls.find((c) => c.url.endsWith("/v1/assets/asset-1/resolve"));
            const two = svc.calls.find((c) => c.url.endsWith("/v1/assets/asset-2/resolve"));
            assert.deepEqual(one.body.constraints, exact);
            assert.equal(two.body.constraints, undefined);
        } finally {
            svc.restore();
        }
    });

    it("consumes.pin false opts out", async () => {
        const svc = stubAssetService();
        try {
            await nodeHandler(async (ctx) => {
                await ctx.assets.resolveSubject("asset-1", { accepts: ["x"] });
                return {};
            })(pinnedRun({ subject: "none", pin: false }));
            const resolve = svc.calls.find((c) => c.url.endsWith("/v1/assets/asset-1/resolve"));
            assert.equal(resolve.body.constraints, undefined);
        } finally {
            svc.restore();
        }
    });
});

describe("{{subject.*}} references", () => {
    it("resolve before the handler: typed whole values, interpolated embedded ones, roles", async () => {
        const svc = stubAssetService();
        try {
            let config;
            const handler = nodeHandler(async (ctx) => {
                config = ctx.config;
                return {};
            });
            await handler(
                subjectEvent({
                    config: {
                        uri: "{{subject.uri}}",
                        url: "{{subject.url}}",
                        count: "{{subject.componentCount}}",
                        label: "asset={{subject.assetId}} rep={{subject.representationId}}",
                        dialogue: "{{subject.component(role=audio.dialogue).uri}}",
                    },
                }),
            );
            assert.deepEqual(config, {
                uri: "s3://b/v.mp4",
                url: "https://signed/v.mp4",
                count: 2,
                label: "asset=asset-1 rep=rep-1",
                dialogue: "s3://b/a.wav",
            });
        } finally {
            svc.restore();
        }
    });

    it("an absent role or unknown accessor fails the run, naming it", async () => {
        const svc = stubAssetService();
        try {
            const handler = nodeHandler(async () => assert.fail("must not run"));
            await assert.rejects(
                handler(subjectEvent({ config: { x: "{{subject.component(role=subtitles).uri}}" } })),
                (err) => err.name === "NodePermanentError" && /no component with role 'subtitles'/.test(err.message),
            );
            await assert.rejects(
                handler(subjectEvent({ config: { x: "{{subject.colour}}" } })),
                /unknown subject accessor 'colour'/,
            );
        } finally {
            svc.restore();
        }
    });

    it("a reference with no subject on the run fails", async () => {
        await assert.rejects(
            subjectRefs.resolveSubjectRefs({ x: "{{subject.uri}}" }, null),
            (err) => err.name === "SubjectRefError",
        );
    });
});

describe("{{assets.*}} references", () => {
    const resolvedItem = {
        decision: "resolved",
        assetId: "logo-1",
        representationId: "rep-logo",
        purpose: "still/thumbnail",
        primaryComponentId: "c1",
        components: [{ component_id: "c1", location: { uri: "s3://b/logo.png", signed_url: "https://s/logo.png" } }],
    };

    it("resolve in one batch per accepts list, deduplicated", async () => {
        const calls = [];
        const out = await assetPreflight.preflightResolveAssets(
            {
                a: "{{assets.logo-1.resolve(accepts=still/thumbnail).url}}",
                b: "x={{assets.logo-1.resolve(accepts=still/thumbnail).uri}}",
                c: "{{assets.logo-1.resolve(accepts=still/thumbnail)}}",
            },
            async (body) => {
                calls.push(body);
                return { data: { results: [resolvedItem] } };
            },
        );
        assert.equal(calls.length, 1);
        assert.deepEqual(calls[0].requests, [{ assetId: "logo-1", constraints: {} }]);
        assert.equal(out.a, "https://s/logo.png");
        assert.equal(out.b, "x=s3://b/logo.png");
        assert.equal(out.c.representationId, "rep-logo");
    });

    it("an unresolved asset, a missing accepts, or no Asset Service throws AssetRefError", async () => {
        await assert.rejects(
            assetPreflight.preflightResolveAssets(
                { a: "{{assets.x.resolve(accepts=proxy).url}}" },
                async () => ({ data: { results: [{ decision: "archived" }] } }),
            ),
            (err) => err.name === "AssetRefError" && /could not be resolved/.test(err.message),
        );
        await assert.rejects(
            assetPreflight.preflightResolveAssets({ a: "{{assets.x.resolve(maxHeight=720).url}}" }, async () => ({})),
            /missing 'accepts'/,
        );
        await assert.rejects(
            assetPreflight.preflightResolveAssets({ a: "{{assets.x.resolve(accepts=proxy).url}}" }, null),
            /no Asset Service is configured/,
        );
    });

    it("through the wrapper: the handler sees the URL, and the ref is consumed lineage", async () => {
        const svc = stubAssetService({ batch: { data: { results: [resolvedItem] } } });
        try {
            let config;
            await nodeHandler(async (ctx) => {
                config = ctx.config;
                return {};
            })(makeEvent({ config: { logo: "{{assets.logo-1.resolve(accepts=still/thumbnail).url}}" } }));
            assert.equal(config.logo, "https://s/logo.png");
            assert.deepEqual(h.detailOf("NodeRunStarted").consumed, [
                { kind: "asset", id: "logo-1", accepts: ["still/thumbnail"] },
            ]);
        } finally {
            svc.restore();
        }
    });
});

describe("grammar parity with Python", () => {
    /** The raw-string pattern of `<name> = re.compile(...)` in a Python module. */
    const pyRegex = (file, name) => {
        const lines = readFileSync(`${PY_CORE}${file}`, "utf8").split("\n");
        const first = lines.findIndex((l) => l.startsWith(`${name} = re.compile(`));
        assert.ok(first >= 0, `${name} not found in ${file}`);
        const call = [];
        for (let i = first; i < lines.length; i++) {
            call.push(lines[i]);
            if (i === first ? lines[i].trimEnd().endsWith(")") : lines[i] === ")") break;
        }
        return [...call.join("\n").matchAll(/r"((?:[^"\\]|\\.)*)"/g)].map((m) => m[1]).join("");
    };

    it("{{subject.*}} patterns are identical", () => {
        assert.equal(subjectRefs.COMPONENT_RE.source, pyRegex("subject_refs.py", "_COMPONENT_RE"));
        assert.equal(subjectRefs.SUBJECT_RE.source, pyRegex("subject_refs.py", "_SUBJECT_RE"));
    });

    it("{{assets.*}} patterns are identical", () => {
        assert.equal(assetPreflight.ASSET_REF_RE.source, pyRegex("asset_preflight.py", "_ASSET_REF_RE"));
        assert.equal(assetPreflight.PARAM_RE.source, pyRegex("asset_preflight.py", "_PARAM_RE"));
    });
});
