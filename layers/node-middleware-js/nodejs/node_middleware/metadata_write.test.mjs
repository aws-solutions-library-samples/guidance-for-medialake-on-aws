/**
 * Tests — JS generation contributions + legacy single-block adapter +
 * MetadataWriteClient (parity with Python).
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test metadata_write.test.mjs
 */

import { describe, it } from "node:test";
import assert from "node:assert/strict";

const { resolveGeneratedBy, toWireGeneratedBy, attributionFromPayload, contributionToGeneratedBy } =
    await import("./generation_attribution.ts");
const {
    normalizeContribution,
    contributionFromResult,
    outputGeneration,
    envelopeGeneration,
    resolveContributions,
    MAX_ENVELOPE_GENERATION,
} = await import("./provenance.ts");
const { MetadataWriteClient } = await import("./metadata_write.ts");
const { MetadataValidationError } = await import("./assets.ts");

/** What the Models service returns on an invoke (its `generation` snapshot). */
const RESULT = {
    provider: { id: "twelvelabs", modelId: "pegasus1.5", region: "us-east-1" },
    diagnostics: { invocationId: "inv-1", promptVersion: "4.0.0", enforcementMode: "tool" },
    generation: {
        invocationId: "inv-1",
        invokedAt: "2026-10-02T21:20:10.000Z",
        enforcementMode: "tool",
        model: { kind: "model", id: "mdl_pegasus", coordinate: "twelvelabs/pegasus1.5", nameAtWrite: "Pegasus 1.5" },
        prompt: {
            kind: "prompt",
            id: "01M3DPF5QVE85DQ512P6KMSZPW",
            version: "4.0.0",
            coordinate: "news-segment-metadata",
            nameAtWrite: "News Segment Metadata",
        },
    },
};
const CONTRIBUTION = {
    role: "segmentation",
    invocationId: "inv-1",
    model: { kind: "model", id: "mdl_pegasus", coordinate: "twelvelabs/pegasus1.5", nameAtWrite: "Pegasus 1.5" },
    assurance: "asserted",
    prompt: {
        kind: "prompt",
        id: "01M3DPF5QVE85DQ512P6KMSZPW",
        version: "4.0.0",
        coordinate: "news-segment-metadata",
        nameAtWrite: "News Segment Metadata",
    },
    hops: 1,
};
const BLOCK = {
    promptId: "01M3DPF5QVE85DQ512P6KMSZPW",
    promptVersion: "4.0.0",
    providerId: "twelvelabs",
    modelId: "pegasus1.5",
    invocationId: "inv-1",
    hops: 1,
};
const contribution = (invocationId, extra = {}) => ({ ...CONTRIBUTION, invocationId, ...extra });

describe("normalizeContribution", () => {
    it("keeps exactly the contract fields", () => {
        assert.deepEqual(normalizeContribution({ ...CONTRIBUTION, x_unknown: 1, invocationId: " inv-1 " }), CONTRIBUTION);
    });
    it("requires an invocation and a model", () => {
        assert.equal(normalizeContribution({ role: "r", model: CONTRIBUTION.model }), undefined);
        assert.equal(normalizeContribution({ role: "r", invocationId: "i" }), undefined);
        assert.equal(normalizeContribution("nope"), undefined);
    });
    it("defaults role and assurance", () => {
        assert.deepEqual(normalizeContribution({ invocationId: "i", model: { id: "m" } }), {
            role: "generation",
            invocationId: "i",
            model: { kind: "model", id: "m", nameAtWrite: "" },
            assurance: "asserted",
        });
    });
});

describe("contributionFromResult", () => {
    it("reads the Models snapshot", () => {
        const out = contributionFromResult(RESULT, { role: "segmentation", promptAlias: "latest" });
        assert.equal(out.prompt.nameAtWrite, "News Segment Metadata");
        assert.equal(out.model.coordinate, "twelvelabs/pegasus1.5");
        assert.equal(out.hops, 0);
        assert.equal(out.promptAlias, "latest");
    });
    it("falls back to provider + diagnostics without names", () => {
        const { generation, ...legacy } = RESULT;
        const out = contributionFromResult(legacy, { role: "r", promptId: "p" });
        assert.deepEqual(out.model, { kind: "model", id: "pegasus1.5", coordinate: "twelvelabs/pegasus1.5", nameAtWrite: "" });
        assert.deepEqual(out.prompt, { kind: "prompt", id: "p", version: "4.0.0", nameAtWrite: "" });
    });
    it("is undefined when nothing identifies a call", () => {
        assert.equal(contributionFromResult({ provider: {} }, { role: "r" }), undefined);
    });
});

describe("legacy single-block adapter (parity with Python)", () => {
    it("projects a contribution onto the single block", () => {
        assert.deepEqual(contributionToGeneratedBy(CONTRIBUTION), BLOCK);
    });
    it("normalises either legacy spelling", () => {
        assert.deepEqual(toWireGeneratedBy({ prompt_id: "p", promptVersion: "3.1.0", hops: 2 }), { promptId: "p", promptVersion: "3.1.0", hops: 2 });
        assert.equal(toWireGeneratedBy({ hops: 2 }), undefined);
    });
    it("reads a forwarded Models response one hop away", () => {
        const block = attributionFromPayload(RESULT, 1);
        assert.equal(block.promptId, "01M3DPF5QVE85DQ512P6KMSZPW");
        assert.equal(block.hops, 1);
    });
    it("carries an explicit legacy block one hop further", () => {
        assert.deepEqual(resolveGeneratedBy({ generatedBy: { promptId: "c", hops: 2 } }), { promptId: "c", hops: 3 });
    });
    it("refuses to pick one of two contributions", () => {
        const a = { generation: [contribution("inv-1")] };
        const b = { generation: [contribution("inv-2")] };
        assert.equal(resolveGeneratedBy({}, { inputs: { inputs: { a, b } } }), undefined);
    });
    it("uses the writer's own call at hop 0", () => {
        const block = resolveGeneratedBy({}, { ctx: { model_invocations: [contribution("inv-9", { hops: 0 })] } });
        assert.equal(block.hops, 0);
        assert.equal(block.modelId, "pegasus1.5");
    });
});

function fakeFetch(status = 200, data = {}) {
    const calls = [];
    const fn = async (url, init) => {
        calls.push({ url: String(url), init, body: JSON.parse(init.body) });
        return new Response(JSON.stringify({ data }), { status });
    };
    return { calls, fn };
}

function client(fetchFn) {
    return new MetadataWriteClient({
        nodeRunId: "nr-9",
        tenantId: "t1",
        correlationId: "c1",
        assetServiceUrl: "https://svc.test",
        fetchFn,
    });
}

describe("MetadataWriteClient", () => {
    // signedFetch needs credentials; the fetchFn override is the test seam the
    // AssetAccessor suite uses too. Skip transport assertions if signing refuses.
    it("stamps createdByRunId and generatedBy on an asset write", async (t) => {
        const f = fakeFetch(200, { metaVersion: 3, alias: "production" });
        try {
            const out = await client(f.fn).writeAssetMetadata("a1", {
                namespace: "descriptive",
                value: { x: 1 },
                generatedBy: { prompt_id: "p" },
                contributions: [CONTRIBUTION, { junk: true }],
            });
            assert.equal(out.metaVersion, 3);
        } catch (e) {
            if (/credential/i.test(String(e))) return t.skip("no signing credentials in this env");
            throw e;
        }
        const body = f.calls[0].body;
        assert.equal(body.createdByRunId, "nr-9");
        assert.deepEqual(body.generatedBy, { promptId: "p" });
        assert.deepEqual(body.contributions, [CONTRIBUTION]);
        assert.ok(f.calls[0].url.endsWith("/v1/assets/a1/metadata"));
    });

    it("carries attribution on segment write and commit", async (t) => {
        const f = fakeFetch(201, { version: 2, alias: "production", segmentIds: ["s1"] });
        try {
            await client(f.fn).writeSegments("a1", { namespace: "n", items: [{}], generatedBy: BLOCK, contributions: [CONTRIBUTION] });
            await client(f.fn).commitSegments("a1", { namespace: "n", version: 2, generatedBy: BLOCK });
        } catch (e) {
            if (/credential/i.test(String(e))) return t.skip("no signing credentials in this env");
            throw e;
        }
        // The model is attributed inside generatedBy, which declares it. A top-level
        // modelId is NOT in ProducedByRequest, and that model forbids extras — so
        // sending one was a 400 on the whole batch rather than a dropped field.
        assert.deepEqual(f.calls[0].body.producedBy, {
            runId: "nr-9",
            generatedBy: BLOCK,
            contributions: [CONTRIBUTION],
        });
        assert.equal(BLOCK.modelId, "pegasus1.5");
        assert.ok(f.calls[1].url.endsWith("/segments/commit"));
        assert.deepEqual(f.calls[1].body.producedBy.generatedBy, BLOCK);
    });

    it("surfaces a 422 as MetadataValidationError", async (t) => {
        const fn = async () =>
            new Response(JSON.stringify({ error: { message: "bad", validationErrors: [{ f: 1 }] } }), {
                status: 422,
            });
        try {
            await client(fn).writeEntityMetadata("e1", { namespace: "n", value: {} });
            assert.fail("expected rejection");
        } catch (e) {
            if (/credential/i.test(String(e))) return t.skip("no signing credentials in this env");
            assert.ok(e instanceof MetadataValidationError);
            assert.deepEqual(e.validationErrors, [{ f: 1 }]);
        }
    });
});


describe("envelope contributions (parity with Python)", () => {
    it("auto: own calls replace inherited, at hop 0 with the step stamped", () => {
        const [records, truncated] = outputGeneration({
            modelInvocations: [contribution("mine")],
            inputs: { generation: [contribution("old")] },
            stepName: "s",
            nodeRunId: "nr",
        });
        assert.deepEqual(records.map((r) => [r.invocationId, r.hops, r.sourceStep, r.sourceNodeRunId]), [["mine", 0, "s", "nr"]]);
        assert.equal(truncated, false);
    });

    it("auto without own calls inherits one hop further", () => {
        const [records] = outputGeneration({ modelInvocations: [], inputs: { generation: [contribution("old", { hops: 1 })] } });
        assert.deepEqual(records.map((r) => [r.invocationId, r.hops]), [["old", 2]]);
    });

    it("append carries own and inherited; pass_through ignores own; none carries nothing", () => {
        const inputs = { generation: [contribution("old")] };
        const mine = [contribution("mine")];
        assert.deepEqual(
            outputGeneration({ modelInvocations: mine, inputs, policy: "append" })[0].map((r) => [r.invocationId, r.hops]),
            [["mine", 0], ["old", 2]],
        );
        assert.deepEqual(
            outputGeneration({ modelInvocations: mine, inputs, policy: "pass_through" })[0].map((r) => r.invocationId),
            ["old"],
        );
        assert.deepEqual(outputGeneration({ modelInvocations: mine, inputs, policy: "none" }), [[], false]);
    });

    it("deduplicates a diamond", () => {
        const a = { generation: [contribution("inv", { hops: 1 })] };
        const b = { generation: [contribution("inv", { hops: 2 })] };
        const [records] = outputGeneration({ modelInvocations: [], inputs: { inputs: { a, b } } });
        assert.equal(records.length, 1);
    });

    it("marks an overflowing list truncated", () => {
        const many = Array.from({ length: MAX_ENVELOPE_GENERATION + 1 }, (_, i) => contribution(`i${i}`));
        const [records, truncated] = outputGeneration({ modelInvocations: [], inputs: { generation: many } });
        assert.equal(records.length, MAX_ENVELOPE_GENERATION);
        assert.equal(truncated, true);
    });

    it("a join of two prompts records both at the writer", () => {
        const join = {
            inputs: {
                a: { generation: [contribution("inv-1")] },
                b: { generation: [contribution("inv-2", { prompt: { ...CONTRIBUTION.prompt, id: "other" } })] },
            },
        };
        const [records, truncated] = resolveContributions({}, { inputs: join });
        assert.equal(truncated, false);
        assert.deepEqual(records.map((r) => r.prompt.id).sort(), ["01M3DPF5QVE85DQ512P6KMSZPW", "other"]);
        assert.ok(records.every((r) => r.hops === 2));
    });

    it("reads an envelope defensively", () => {
        const [records, truncated] = envelopeGeneration({ generation: [{ junk: 1 }, CONTRIBUTION], generation_truncated: true });
        assert.deepEqual(records, [CONTRIBUTION]);
        assert.equal(truncated, true);
        assert.deepEqual(envelopeGeneration(null), [[], false]);
    });
});
