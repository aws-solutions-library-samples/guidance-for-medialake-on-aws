/**
 * Tests for the JS `{{nodes.*}}` / `{{prev.*}}` config-variable resolver —
 * the peer of `medialake_node_core/node_variable_resolver.py`. Before this
 * resolver existed, JS nodes declared `supports_variables: true` while the
 * runtime passed every reference through verbatim.
 *
 * Mirrors the Python resolver's semantics:
 * - full-string reference → raw resolved value (type preserved)
 * - partial reference in a larger string → stringified substitution
 * - unresolvable reference → UnresolvedReferenceError listing every miss
 * - trigger alias with no output.json → seeded trigger payload fallback
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test node_variable_resolver.test.mjs
 */
import { describe, it } from "node:test";
import assert from "node:assert/strict";

const { S3Helpers, resolveNodeVariables } = await import("./index.ts");

const DATA_BUCKET = "media-lake-data";
const PREFIX = "executions/tenant-1/pipe-1/exec-1/";

function makeHelpers() {
    const objects = new Map();
    const transport = {
        objects,
        async putObject() {},
        async copyObject() {},
        async getObject({ bucket, key }) {
            const obj = objects.get(`${bucket}/${key}`);
            if (!obj) {
                const err = new Error("NoSuchKey");
                err.name = "NoSuchKey";
                throw err;
            }
            return obj;
        },
    };
    const helpers = new S3Helpers({
        bucket: DATA_BUCKET,
        tenantId: "tenant-1",
        pipelineId: "pipe-1",
        executionId: "exec-1",
        correlationId: "corr-1",
        transport,
    });
    const seed = (key, value) => {
        objects.set(`${DATA_BUCKET}/${key}`, new TextEncoder().encode(JSON.stringify(value)));
    };
    return { helpers, seed };
}

const seedNodeOutput = (seed, instanceId, data) =>
    seed(`${PREFIX}nodes/${instanceId}/output.json`, {
        data,
        source_instance_id: instanceId,
        source_handle: "",
        artifacts: {},
    });

describe("resolveNodeVariables", () => {
    it("full-string {{nodes.*}} reference preserves the resolved type", async () => {
        const { helpers, seed } = makeHelpers();
        seedNodeOutput(seed, "n_up", { asset_id: "a-1", count: 7, flags: { hot: true } });

        const resolved = await resolveNodeVariables(
            {
                asset: "{{nodes.upstream.output.asset_id}}",
                n: "{{nodes.upstream.output.count}}",
                nested: "{{nodes.upstream.output.flags.hot}}",
            },
            { aliases: { upstream: "n_up" }, s3: helpers },
        );

        assert.equal(resolved.asset, "a-1");
        assert.equal(resolved.n, 7); // number, not "7"
        assert.equal(resolved.nested, true);
    });

    it("partial references stringify inside the larger string", async () => {
        const { helpers, seed } = makeHelpers();
        seedNodeOutput(seed, "n_up", { asset_id: "a-1", count: 7 });

        const resolved = await resolveNodeVariables(
            { label: "asset {{nodes.up.output.asset_id}} seen {{nodes.up.output.count}}x" },
            { aliases: { up: "n_up" }, s3: helpers },
        );
        assert.equal(resolved.label, "asset a-1 seen 7x");
    });

    it("leaves an inline prompt's content alone and still resolves its variables", async () => {
        const { helpers, seed } = makeHelpers();
        seedNodeOutput(seed, "n_up", { a: "x", b: "y" });

        const resolved = await resolveNodeVariables(
            {
                prompt: {
                    inline: { body: "Say {{greeting}} about {{nodes.up.output.a}}" },
                    label: "{{nodes.up.output.a}}",
                },
                variables: { greeting: "{{nodes.up.output.b}}" },
            },
            { aliases: { up: "n_up" }, s3: helpers },
        );
        assert.equal(resolved.prompt.inline.body, "Say {{greeting}} about {{nodes.up.output.a}}");
        assert.equal(resolved.prompt.label, "x");
        assert.deepEqual(resolved.variables, { greeting: "y" });
    });

    it("walks nested objects and arrays", async () => {
        const { helpers, seed } = makeHelpers();
        seedNodeOutput(seed, "n_up", { uri: "s3://b/k" });

        const resolved = await resolveNodeVariables(
            {
                outer: { inner: "{{nodes.up.output.uri}}" },
                list: ["{{nodes.up.output.uri}}", 42],
            },
            { aliases: { up: "n_up" }, s3: helpers },
        );
        assert.equal(resolved.outer.inner, "s3://b/k");
        assert.deepEqual(resolved.list, ["s3://b/k", 42]);
    });

    it("unresolvable references throw, listing every one", async () => {
        const { helpers, seed } = makeHelpers();
        seedNodeOutput(seed, "n_up", { asset_id: "a-1" });
        const logged = [];

        await assert.rejects(
            resolveNodeVariables(
                {
                    unknownAlias: "{{nodes.ghost.output.asset_id}}",
                    missingPath: "{{nodes.up.output.no.such.path}}",
                    embedded: "x/{{nodes.up.output.nope}}/y",
                    fine: "{{nodes.up.output.asset_id}}",
                },
                {
                    aliases: { up: "n_up" },
                    s3: helpers,
                    logger: { error: (m, extra) => logged.push({ m, extra }) },
                },
            ),
            (err) => {
                assert.equal(err.name, "UnresolvedReferenceError");
                assert.deepEqual(err.references.map(([ref]) => ref).sort(), [
                    "{{nodes.ghost.output.asset_id}}",
                    "{{nodes.up.output.no.such.path}}",
                    "{{nodes.up.output.nope}}",
                ]);
                assert.match(err.references.find(([r]) => r.includes("ghost"))[1], /no node has alias 'ghost'/);
                return true;
            },
        );
        assert.equal(logged.length, 3);
    });

    it("{{prev.*}} is refused rather than resolved", async () => {
        // It meant input_sources[0] — "whichever inbound edge the compiler ordered
        // first" — so in a fan-in it named a different upstream depending on edge
        // order, and inserting a node upstream silently repointed it. Resolving it
        // to a plausible value was the dangerous behaviour, not the missing one.
        const { helpers, seed } = makeHelpers();
        seedNodeOutput(seed, "n_before", { proxy: { uri: "s3://d/p.webp" } });

        await assert.rejects(
            () =>
                resolveNodeVariables(
                    { source: "{{prev.output.proxy.uri}}" },
                    { aliases: {}, s3: helpers, prevInstanceId: "n_before" },
                ),
            (err) => {
                assert.equal(err.name, "PrevReferenceError");
                assert.match(err.message, /\{\{nodes\.<alias>\.output\.<path>\}\}/);
                return true;
            },
        );
    });

    it("refuses a {{prev.*}} embedded in a larger string too", async () => {
        const { helpers } = makeHelpers();
        await assert.rejects(
            () =>
                resolveNodeVariables(
                    { cmd: "ffmpeg -i {{prev.output.proxy.uri}} out.mp4" },
                    { aliases: {}, s3: helpers, prevInstanceId: "n_before" },
                ),
            (err) => err.name === "PrevReferenceError",
        );
    });

    it("trigger alias with no output.json falls back to the seeded payload", async () => {
        const { helpers, seed } = makeHelpers();
        // Canonical flat trigger payload — no nodes/<id>/output.json exists.
        seed(`${PREFIX}trigger/payload.json`, {
            asset_id: "a-trig",
            uri: "s3://ingest/orig.mp4",
        });

        const resolved = await resolveNodeVariables(
            { asset: "{{nodes.manual_trigger.output.asset_id}}" },
            { aliases: { manual_trigger: "n_trigger" }, triggerInstances: ["n_trigger"], s3: helpers },
        );
        assert.equal(resolved.asset, "a-trig");
    });

    it("a non-trigger node with no output.json never reads the trigger payload", async () => {
        const { helpers, seed } = makeHelpers();
        seed(`${PREFIX}trigger/payload.json`, { asset_id: "a-trig" });
        // shot_detect did not run: no output.json. Before, the trigger payload
        // stood in for it and this resolved to the trigger's asset id.
        await assert.rejects(
            resolveNodeVariables(
                { asset: "{{nodes.shot_detect.output.asset_id}}" },
                {
                    aliases: { manual_trigger: "n_trigger", shot_detect: "n_detect" },
                    triggerInstances: ["n_trigger"],
                    s3: helpers,
                },
            ),
            (err) => err.name === "UnresolvedReferenceError" && /has no output/.test(err.message),
        );
    });

    it("legacy detail-envelope trigger payloads are flattened", async () => {
        const { helpers, seed } = makeHelpers();
        seed(`${PREFIX}trigger/payload.json`, {
            detail: { asset_id: "a-legacy", tenant_id: "tenant-1" },
        });

        const resolved = await resolveNodeVariables(
            { asset: "{{nodes.trigger.output.asset_id}}" },
            { aliases: { trigger: "n_trigger" }, triggerInstances: ["n_trigger"], s3: helpers },
        );
        assert.equal(resolved.asset, "a-legacy");
    });

    it("does not mutate the input config", async () => {
        const { helpers, seed } = makeHelpers();
        seedNodeOutput(seed, "n_up", { asset_id: "a-1" });
        const config = { asset: "{{nodes.up.output.asset_id}}" };

        await resolveNodeVariables(config, { aliases: { up: "n_up" }, s3: helpers });
        assert.equal(config.asset, "{{nodes.up.output.asset_id}}");
    });
});

describe("list indexes and ?? defaults", () => {
    const run = async (config, data = { items: [{ t: "a" }, { t: "b" }], n: 0 }) => {
        const { helpers, seed } = makeHelpers();
        seedNodeOutput(seed, "n_src", data);
        return resolveNodeVariables(config, { aliases: { src: "n_src" }, s3: helpers });
    };

    it("indexes lists with [n], negative from the end, and numeric segments", async () => {
        const out = await run({
            first: "{{nodes.src.output.items[0].t}}",
            last: "{{nodes.src.output.items[-1].t}}",
            dotted: "{{nodes.src.output.items.1.t}}",
        });
        assert.equal(out.first, "a");
        assert.equal(out.last, "b");
        assert.equal(out.dotted, "b");
    });

    it("treats an index past the end as unresolved", async () => {
        await assert.rejects(run({ gone: "{{nodes.src.output.items[5].t}}" }), (err) => {
            assert.equal(err.name, "UnresolvedReferenceError");
            assert.match(err.message, /items\[5\]/);
            return true;
        });
    });

    it("uses a default when the value is missing, keeping its type", async () => {
        const out = await run({
            lang: '{{nodes.src.output.lang ?? "en"}}',
            count: "{{nodes.src.output.count??3}}",
            off: "{{nodes.src.output.flag ?? false}}",
            none: "{{nodes.src.output.x ?? null}}",
            zero: '{{nodes.src.output.n ?? 5}}',
        });
        assert.deepEqual(out, { lang: "en", count: 3, off: false, none: null, zero: 0 });
    });

    it("embeds a default in a larger string", async () => {
        const out = await run({ key: 'out/{{nodes.src.output.lang ?? "en"}}/{{nodes.src.output.x ?? null}}.json' });
        assert.equal(out.key, "out/en/.json");
    });

    it("uses the default when the alias is unknown", async () => {
        const out = await run({ v: '{{nodes.ghost.output.v ?? "d"}}' });
        assert.equal(out.v, "d");
    });
});
