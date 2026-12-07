/**
 * Tests for AssetAccessor — resolveSubject / registerRepresentation / reclassifyRepresentation.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test assets.test.mjs
 *
 * Node 24 native type-stripping allows direct .ts import without a build step.
 */

import { describe, it } from "node:test";
import assert from "node:assert/strict";

const {
    AssetAccessor,
    PurposeForbidden,
    MetadataValidationError,
    SubjectUnavailable,
    SubjectUnresolved,
    SubjectArchived,
    SubjectAmbiguous,
    SubjectDenied,
} = await import("./assets.ts");

// ---------------------------------------------------------------------------
// Helper: build an AssetAccessor with an injected fetchFn
// ---------------------------------------------------------------------------

function makeAccessor(fetchFn, overrides = {}) {
    return new AssetAccessor({
        assetServiceUrl: "https://assets.execute-api.us-east-1.amazonaws.com",
        tenantId: "tenant-test",
        correlationId: "corr-test-001",
        fetchFn,
        ...overrides,
    });
}

// ---------------------------------------------------------------------------
// 1. resolveSubject() — unwraps the envelope into a component list
// ---------------------------------------------------------------------------

/**
 * A minimal 200 resolve body with `n` components, in the shape the Asset Service
 * ACTUALLY returns.
 *
 * The envelope is camelCase (`representationId`, `primaryComponentId`) but each
 * component keeps its own producer-declared snake_case keys (`component_id`) and
 * carries its location fields NESTED under `location`, not flat.
 *
 * This fixture previously fabricated flat camelCase components, which matched the
 * client's (wrong) parsing rather than the service. Both agreed, both were wrong,
 * and the suite passed while every real resolve produced components with
 * `componentId: ""` and `uri: null` — so `primary()` threw "component comp-x is
 * not part of rep-y" against a live API that had returned a perfectly good
 * component. Verified against a dev environment: keys are
 * ['availability','checksum_algorithm','component_id','connector_id',
 *  'content_hash','entity_type','format','kind','layout','location',
 *  'representation_id','role','size_bytes','tenant_id'].
 */
function resolvedBody({ components, primaryComponentId, purpose = "proxy/viewing", signed = false }) {
    return {
        data: {
            decision: "resolved",
            representationId: "rep-abc-123",
            purpose,
            structure: components.length > 1 ? "multi_track_package" : "single_file",
            primaryComponentId,
            components: components.map((c) => ({
                component_id: c.id,
                role: c.role,
                kind: c.kind ?? "video",
                location: {
                    uri: c.uri ?? `s3://bucket/${c.id}`,
                    ...(signed ? { signed_url: `https://signed.example.com/${c.id}` } : {}),
                },
            })),
        },
    };
}

describe("AssetAccessor.resolveSubject — resolved", () => {
    it("POSTs accepts/components/sign and returns a component list", async () => {
        const calls = [];
        const fetchFn = async (url, init) => {
            calls.push({ url, method: init.method, body: JSON.parse(init.body ?? "{}") });
            return new Response(
                JSON.stringify(
                    resolvedBody({
                        components: [{ id: "comp-1", role: "primary" }],
                        primaryComponentId: "comp-1",
                    }),
                ),
                { status: 200, headers: { "Content-Type": "application/json" } },
            );
        };

        const accessor = makeAccessor(fetchFn);
        const subject = await accessor.resolveSubject("asset-xyz", {
            accepts: ["proxy/viewing", "source/original"],
        });

        assert.equal(calls.length, 1, "the inventory call is the only call until url() is used");
        assert.ok(calls[0].url.endsWith("/v1/assets/asset-xyz/resolve"));
        assert.deepEqual(calls[0].body.accepts, ["proxy/viewing", "source/original"]);
        assert.equal(calls[0].body.components, "primary");
        assert.equal(calls[0].body.sign, false, "the inventory is fetched UNSIGNED");

        assert.equal(subject.representationId, "rep-abc-123");
        assert.equal(subject.purpose, "proxy/viewing");
        assert.deepEqual(subject.purposeRequested, ["proxy/viewing", "source/original"]);
        assert.equal(subject.components.length, 1);
        assert.equal(subject.primary().componentId, "comp-1");
    });

    it("components is always an array, even for a single file", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify(
                    resolvedBody({
                        components: [{ id: "comp-only", role: "primary" }],
                        primaryComponentId: "comp-only",
                    }),
                ),
                { status: 200 },
            );
        const subject = await makeAccessor(fetchFn).resolveSubject("a", {
            accepts: ["source/original"],
        });
        assert.ok(Array.isArray(subject.components));
        assert.equal(subject.components.length, 1);
    });

    it("byRole matches a bare slot and its discriminators", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify(
                    resolvedBody({
                        components: [
                            { id: "c-v", role: "video" },
                            { id: "c-a1", role: "audio.dialogue" },
                            { id: "c-a2", role: "audio.music" },
                        ],
                        primaryComponentId: null,
                    }),
                ),
                { status: 200 },
            );
        const subject = await makeAccessor(fetchFn).resolveSubject("a", {
            accepts: ["master/preservation"],
            components: "all",
        });
        assert.deepEqual(
            subject.byRole("audio").map((c) => c.componentId),
            ["c-a1", "c-a2"],
        );
        assert.deepEqual(subject.byRole("video").map((c) => c.componentId), ["c-v"]);
    });

    it("primary() throws SubjectAmbiguous when there is no single entry point", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify(
                    resolvedBody({
                        components: [
                            { id: "c-a1", role: "audio.dialogue" },
                            { id: "c-a2", role: "audio.music" },
                        ],
                        primaryComponentId: null,
                    }),
                ),
                { status: 200 },
            );
        const subject = await makeAccessor(fetchFn).resolveSubject("a", {
            accepts: ["stem/audio"],
            components: "all",
        });
        assert.throws(() => subject.primary(), SubjectAmbiguous);
    });

    it("sends constraints and region when provided, omits them otherwise", async () => {
        const calls = [];
        const fetchFn = async (_url, init) => {
            calls.push(JSON.parse(init.body ?? "{}"));
            return new Response(
                JSON.stringify(
                    resolvedBody({
                        components: [{ id: "c", role: "primary" }],
                        primaryComponentId: "c",
                    }),
                ),
                { status: 200 },
            );
        };
        const accessor = makeAccessor(fetchFn);
        await accessor.resolveSubject("a", {
            accepts: ["proxy/editing"],
            constraints: { maxHeight: 1080 },
            region: "eu-west-1",
        });
        assert.deepEqual(calls[0].constraints, { maxHeight: 1080 });
        assert.equal(calls[0].region, "eu-west-1");

        await accessor.resolveSubject("b", { accepts: ["proxy/editing"] });
        assert.ok(!("constraints" in calls[1]));
        assert.ok(!("region" in calls[1]));
    });
});

// ---------------------------------------------------------------------------
// 2. Lazy signing — one extra round trip, memoized
// ---------------------------------------------------------------------------

describe("AssetAccessor.resolveSubject — lazy signing", () => {
    it("signs on first url() and reuses it afterwards", async () => {
        const bodies = [];
        const fetchFn = async (_url, init) => {
            const body = JSON.parse(init.body ?? "{}");
            bodies.push(body);
            return new Response(
                JSON.stringify(
                    resolvedBody({
                        components: [
                            { id: "c-1", role: "video" },
                            { id: "c-2", role: "audio" },
                        ],
                        primaryComponentId: "c-1",
                        signed: body.sign === true,
                    }),
                ),
                { status: 200 },
            );
        };

        const subject = await makeAccessor(fetchFn).resolveSubject("a", {
            accepts: ["master/preservation"],
            components: "all",
        });
        assert.equal(bodies.length, 1, "no signing during resolve");

        const first = await subject.url("c-1");
        assert.equal(first, "https://signed.example.com/c-1");
        assert.equal(bodies.length, 2, "exactly one signing round trip");
        assert.equal(bodies[1].sign, true);

        // A second component costs NOTHING: one signed resolve covered them all.
        const second = await subject.url("c-2");
        assert.equal(second, "https://signed.example.com/c-2");
        assert.equal(bodies.length, 2, "signing is memoized across components");
    });

    it("url() falls back to the raw uri when the service returns no signedUrl", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify(
                    resolvedBody({
                        components: [{ id: "c-1", role: "primary", uri: "s3://my-bucket/key" }],
                        primaryComponentId: "c-1",
                    }),
                ),
                { status: 200 },
            );
        const subject = await makeAccessor(fetchFn).resolveSubject("a", {
            accepts: ["source/original"],
        });
        assert.equal(await subject.url(), "s3://my-bucket/key");
    });
});

// ---------------------------------------------------------------------------
// 2b. Every refusal is its own error — no more availability:"pending"
// ---------------------------------------------------------------------------

describe("AssetAccessor.resolveSubject — typed refusals", () => {
    const cases = [
        {
            name: "404 absent → SubjectUnresolved",
            status: 404,
            body: { error: { code: "REPRESENTATION_UNAVAILABLE", reason: "absent" } },
            expected: SubjectUnresolved,
        },
        {
            name: "403 → SubjectDenied",
            status: 403,
            body: { error: { code: "FORBIDDEN", reason: "denied" } },
            expected: SubjectDenied,
        },
        {
            name: "404 in_glacier → SubjectArchived",
            status: 404,
            body: { error: { code: "REPRESENTATION_UNAVAILABLE", reason: "in_glacier" } },
            expected: SubjectArchived,
        },
        {
            name: "200 decision=archived → SubjectArchived",
            status: 200,
            body: { data: { decision: "archived" } },
            expected: SubjectArchived,
        },
        {
            name: "200 decision=ambiguous → SubjectAmbiguous",
            status: 200,
            body: { data: { decision: "ambiguous" } },
            expected: SubjectAmbiguous,
        },
        {
            name: "200 decision=no_match → SubjectUnresolved",
            status: 200,
            body: { data: { decision: "no_match" } },
            expected: SubjectUnresolved,
        },
    ];

    for (const c of cases) {
        it(c.name, async () => {
            const fetchFn = async () =>
                new Response(JSON.stringify(c.body), { status: c.status });
            await assert.rejects(
                () => makeAccessor(fetchFn).resolveSubject("asset-x", { accepts: ["proxy/viewing"] }),
                (err) => {
                    assert.ok(err instanceof c.expected, `expected ${c.expected.name}, got ${err.name}`);
                    // Every refusal names the asset and what was asked for, because
                    // "pending" with neither is what sent callers probing payloads.
                    assert.equal(err.assetId, "asset-x");
                    assert.deepEqual(err.accepts, ["proxy/viewing"]);
                    assert.ok(err instanceof SubjectUnavailable, "all refusals share a base class");
                    return true;
                },
            );
        });
    }
});

// ---------------------------------------------------------------------------
// 3. reclassifyRepresentation() — 422 → throws PurposeForbidden
// ---------------------------------------------------------------------------

describe("AssetAccessor.reclassifyRepresentation — 422 PurposeForbidden", () => {
    it("throws PurposeForbidden on HTTP 422", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify({
                    data: null,
                    error: {
                        code: "REPRESENTATION_PURPOSE_FORBIDDEN",
                        message: "Cannot add 'master' to a source_original representation",
                    },
                }),
                { status: 422 },
            );

        const accessor = makeAccessor(fetchFn);

        await assert.rejects(
            () =>
                accessor.reclassifyRepresentation({
                    assetId: "asset-x",
                    representationId: "rep-x",
                    addPurposes: ["master"],
                }),
            (err) => {
                assert.ok(err instanceof PurposeForbidden, "should be PurposeForbidden");
                assert.ok(
                    err.message.includes("Cannot add"),
                    `message should contain the server reason, got: ${err.message}`,
                );
                return true;
            },
        );
    });

    it("PurposeForbidden message falls back when error.message absent", async () => {
        const fetchFn = async () =>
            new Response(JSON.stringify({ data: null, error: {} }), { status: 422 });

        const accessor = makeAccessor(fetchFn);

        await assert.rejects(
            () =>
                accessor.reclassifyRepresentation({
                    assetId: "asset-y",
                    representationId: "rep-y",
                    addPurposes: ["original"],
                }),
            (err) => {
                assert.ok(err instanceof PurposeForbidden);
                assert.ok(err.message.length > 0, "fallback message should be non-empty");
                return true;
            },
        );
    });

    it("returns data on 200 and unwraps camelCase", async () => {
        const calls = [];

        const fetchFn = async (url, init) => {
            calls.push({ url, method: init.method, body: JSON.parse(init.body ?? "{}") });
            return new Response(
                JSON.stringify({
                    data: {
                        assetId: "asset-r",
                        representationId: "rep-r",
                        purposes: ["original", "editing_proxy"],
                        version: 2,
                        technicalChanged: false,
                    },
                }),
                { status: 200 },
            );
        };

        const accessor = makeAccessor(fetchFn);
        const result = await accessor.reclassifyRepresentation({
            assetId: "asset-r",
            representationId: "rep-r",
            addPurposes: ["original"],
            removePurposes: ["source_original"],
        });

        assert.ok(
            calls[0].url.endsWith("/v1/assets/asset-r/representations/rep-r"),
            `URL should end correctly, got: ${calls[0].url}`,
        );
        assert.equal(calls[0].method, "PATCH");
        assert.deepEqual(calls[0].body.addPurposes, ["original"]);
        assert.deepEqual(calls[0].body.removePurposes, ["source_original"]);

        assert.equal(result.assetId, "asset-r");
        assert.equal(result.representationId, "rep-r");
        assert.deepEqual(result.purposes, ["original", "editing_proxy"]);
        assert.equal(result.version, 2);
        assert.equal(result.technicalChanged, false);
    });

    it("omits removePurposes/technical/status when not provided", async () => {
        const calls = [];

        const fetchFn = async (_url, init) => {
            calls.push({ body: JSON.parse(init.body ?? "{}") });
            return new Response(
                JSON.stringify({
                    data: {
                        assetId: "asset-s",
                        representationId: "rep-s",
                        purposes: ["editing_proxy"],
                        version: 1,
                        technicalChanged: false,
                    },
                }),
                { status: 200 },
            );
        };

        const accessor = makeAccessor(fetchFn);
        await accessor.reclassifyRepresentation({
            assetId: "asset-s",
            representationId: "rep-s",
            addPurposes: ["editing_proxy"],
        });

        const body = calls[0].body;
        assert.ok(!("removePurposes" in body), "removePurposes should be omitted");
        assert.ok(!("technical" in body), "technical should be omitted");
        assert.ok(!("status" in body), "status should be omitted");
        assert.deepEqual(body.addPurposes, ["editing_proxy"]);
    });

    it("throws with the status on a 502 instead of returning a versionless envelope", async () => {
        // API Gateway's Lambda-error body, as returned by the deployed Assets API.
        const fetchFn = async () =>
            new Response(JSON.stringify({ message: "Internal server error" }), { status: 502 });

        const accessor = makeAccessor(fetchFn);

        await assert.rejects(
            () =>
                accessor.reclassifyRepresentation({
                    assetId: "asset-z",
                    representationId: "rep-z",
                    addPurposes: ["source/original"],
                    technical: { format: "mxf" },
                }),
            (err) => {
                assert.ok(!(err instanceof PurposeForbidden));
                assert.equal(err.status, 502);
                assert.ok(err.message.includes("502"), `got: ${err.message}`);
                return true;
            },
        );
    });

    it("throws with the status on a 404", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify({ data: null, error: { code: "NOT_FOUND", message: "no rep" } }),
                { status: 404 },
            );

        const accessor = makeAccessor(fetchFn);

        await assert.rejects(
            () =>
                accessor.reclassifyRepresentation({
                    assetId: "asset-z",
                    representationId: "rep-missing",
                    addPurposes: [],
                }),
            (err) => {
                assert.equal(err.status, 404);
                assert.ok(err.message.includes("no rep"), `got: ${err.message}`);
                return true;
            },
        );
    });
});

// ---------------------------------------------------------------------------
// 4. registerRepresentation() — posts camelCase derivedFrom, unwraps data → representationId
// ---------------------------------------------------------------------------

describe("AssetAccessor.registerRepresentation — posts camelCase, unwraps data", () => {
    it("POSTs to /v1/assets/{id}/representations and returns representationId", async () => {
        const calls = [];

        const fetchFn = async (url, init) => {
            calls.push({ url, method: init.method, body: JSON.parse(init.body ?? "{}"), headers: init.headers });
            return new Response(
                JSON.stringify({
                    data: {
                        assetId: "asset-reg",
                        representationId: "rep-new-456",
                        purposes: ["editing_proxy"],
                        version: 1,
                    },
                }),
                { status: 201, headers: { "Content-Type": "application/json" } },
            );
        };

        const accessor = makeAccessor(fetchFn);
        const result = await accessor.registerRepresentation("asset-reg", {
            purposes: ["editing_proxy"],
            structure: "single_file",
            technical: { codec: "h264", bitrate: 5000 },
            derivedFrom: { representationId: "rep-original" },
            components: [{ uri: "s3://bucket/key.mp4", role: "media" }],
        });

        // URL shape
        assert.ok(
            calls[0].url.endsWith("/v1/assets/asset-reg/representations"),
            `URL should end correctly, got: ${calls[0].url}`,
        );
        assert.equal(calls[0].method, "POST");

        // Request body — derivedFrom in camelCase
        assert.deepEqual(calls[0].body.derivedFrom, { representationId: "rep-original" });
        assert.equal(calls[0].body.structure, "single_file");
        assert.deepEqual(calls[0].body.purposes, ["editing_proxy"]);

        // Headers
        const headers = calls[0].headers;
        const h = (k) => (headers instanceof Headers ? headers.get(k) : headers[k]);
        assert.equal(h("X-Tenant-Id"), "tenant-test");
        assert.equal(h("X-Correlation-Id"), "corr-test-001");

        // Return value: unwrapped data
        assert.equal(result.assetId, "asset-reg");
        assert.equal(result.representationId, "rep-new-456");
        assert.deepEqual(result.purposes, ["editing_proxy"]);
        assert.equal(result.version, 1);
    });

    it("omits derivedFrom when not provided", async () => {
        const calls = [];

        const fetchFn = async (_url, init) => {
            calls.push({ body: JSON.parse(init.body ?? "{}") });
            return new Response(
                JSON.stringify({
                    data: {
                        assetId: "asset-nd",
                        representationId: "rep-nd",
                        purposes: ["source_original"],
                        version: 1,
                    },
                }),
                { status: 201 },
            );
        };

        const accessor = makeAccessor(fetchFn);
        await accessor.registerRepresentation("asset-nd", {
            purposes: ["source_original"],
            structure: "single_file",
            technical: { codec: "prores" },
            components: [{ uri: "s3://bucket/raw.mov", role: "media" }],
        });

        assert.ok(!("derivedFrom" in calls[0].body), "derivedFrom should be omitted when not provided");
    });

    it("includes producedBy when provided", async () => {
        const calls = [];

        const fetchFn = async (_url, init) => {
            calls.push({ body: JSON.parse(init.body ?? "{}") });
            return new Response(
                JSON.stringify({
                    data: {
                        assetId: "asset-pb",
                        representationId: "rep-pb",
                        purposes: ["editing_proxy"],
                        version: 1,
                    },
                }),
                { status: 201 },
            );
        };

        const accessor = makeAccessor(fetchFn);
        await accessor.registerRepresentation("asset-pb", {
            purposes: ["editing_proxy"],
            structure: "single_file",
            technical: {},
            components: [],
            producedBy: { kind: "node_run", nodeRunId: "run-42" },
        });

        assert.deepEqual(calls[0].body.producedBy, { kind: "node_run", nodeRunId: "run-42" });
    });
});

// ---------------------------------------------------------------------------
// 5. Missing assetServiceUrl guard
// ---------------------------------------------------------------------------

describe("AssetAccessor — missing assetServiceUrl", () => {
    it("resolveSubject throws when assetServiceUrl is undefined", async () => {
        const accessor = new AssetAccessor({
            assetServiceUrl: undefined,
            tenantId: "t",
            correlationId: "c",
            fetchFn: async () => new Response("{}", { status: 200 }),
        });

        await assert.rejects(
            () => accessor.resolveSubject("asset-x", { accepts: ["proxy/viewing"] }),
            (err) => {
                assert.ok(err instanceof Error);
                assert.ok(err.message.toLowerCase().includes("asset"), `message: ${err.message}`);
                return true;
            },
        );
    });

    it("registerRepresentation throws when assetServiceUrl is empty string", async () => {
        const accessor = new AssetAccessor({
            assetServiceUrl: "",
            tenantId: "t",
            correlationId: "c",
            fetchFn: async () => new Response("{}", { status: 200 }),
        });

        await assert.rejects(
            () =>
                accessor.registerRepresentation("asset-x", {
                    purposes: ["editing_proxy"],
                    structure: "single_file",
                    technical: {},
                    components: [],
                }),
            (err) => {
                assert.ok(err instanceof Error);
                return true;
            },
        );
    });
});

// ---------------------------------------------------------------------------
// 6. updateMetadata() — PATCHes /v1/assets/{id}/metadata
// ---------------------------------------------------------------------------

describe("AssetAccessor.updateMetadata — PATCH /v1/assets/{id}/metadata", () => {
    it("PATCHes the correct URL with namespace-scoped body and returns data", async () => {
        const calls = [];

        const fetchFn = async (url, init) => {
            calls.push({ url, method: init.method, body: JSON.parse(init.body ?? "{}"), headers: init.headers });
            return new Response(
                JSON.stringify({
                    data: {
                        assetId: "a1",
                        complianceStatus: "compliant",
                        validationErrors: [],
                    },
                }),
                { status: 200, headers: { "Content-Type": "application/json" } },
            );
        };

        const accessor = makeAccessor(fetchFn);
        const result = await accessor.updateMetadata("a1", {
            namespace: "technical",
            metadata: { codec: "h264", bitrate: 5000 },
        });

        // Exactly one call
        assert.equal(calls.length, 1, "exactly one fetch call");

        // URL
        assert.ok(
            calls[0].url.endsWith("/v1/assets/a1/metadata"),
            `URL should end with /v1/assets/a1/metadata, got: ${calls[0].url}`,
        );
        assert.equal(calls[0].method, "PATCH");

        // Body is namespace-scoped: { [namespace]: metadata }
        assert.deepEqual(calls[0].body, { technical: { codec: "h264", bitrate: 5000 } });

        // Headers
        const headers = calls[0].headers;
        const h = (k) => (headers instanceof Headers ? headers.get(k) : headers[k]);
        assert.equal(h("X-Tenant-Id"), "tenant-test");
        assert.equal(h("X-Correlation-Id"), "corr-test-001");
        assert.equal(h("Content-Type"), "application/json");

        // Return value
        assert.equal(result.assetId, "a1");
        assert.equal(result.complianceStatus, "compliant");
        assert.deepEqual(result.validationErrors, []);
    });

    it("falls back assetId to argument when absent from data", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify({ data: { complianceStatus: null } }),
                { status: 200 },
            );

        const accessor = makeAccessor(fetchFn);
        const result = await accessor.updateMetadata("asset-fallback", {
            namespace: "rights",
            metadata: { owner: "studio" },
        });

        assert.equal(result.assetId, "asset-fallback");
        assert.equal(result.complianceStatus, null);
        assert.deepEqual(result.validationErrors, []);
    });

    it("throws MetadataValidationError on HTTP 422 with validationErrors", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify({
                    error: {
                        code: "ASSET_VALIDATION_FAILED",
                        message: "Schema validation failed",
                        validationErrors: [
                            { field: "technical.codec", message: "must be one of [h264, h265, prores]" },
                        ],
                    },
                }),
                { status: 422 },
            );

        const accessor = makeAccessor(fetchFn);

        await assert.rejects(
            () =>
                accessor.updateMetadata("a1", {
                    namespace: "technical",
                    metadata: { codec: "divx" },
                }),
            (err) => {
                assert.ok(err instanceof MetadataValidationError, `expected MetadataValidationError, got ${err.constructor.name}`);
                assert.ok(err.message.includes("Schema validation failed"), `message: ${err.message}`);
                assert.ok(Array.isArray(err.validationErrors), "validationErrors should be an array");
                assert.equal(err.validationErrors.length, 1);
                assert.equal(err.validationErrors[0].field, "technical.codec");
                return true;
            },
        );
    });

    it("throws MetadataValidationError with empty validationErrors when 422 body has none", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify({ error: { code: "ASSET_VALIDATION_FAILED", message: "bad input" } }),
                { status: 422 },
            );

        const accessor = makeAccessor(fetchFn);

        await assert.rejects(
            () =>
                accessor.updateMetadata("a1", { namespace: "technical", metadata: {} }),
            (err) => {
                assert.ok(err instanceof MetadataValidationError);
                assert.deepEqual(err.validationErrors, []);
                return true;
            },
        );
    });
});

// ---------------------------------------------------------------------------
// 7. findRepresentation() — GET /v1/assets/{id}, returns repId by purpose
// ---------------------------------------------------------------------------

describe("AssetAccessor.findRepresentation — GET /v1/assets/{id}", () => {
    it("GETs the correct URL and returns representationId matching purpose", async () => {
        const calls = [];

        const fetchFn = async (url, init) => {
            calls.push({ url, method: init.method, headers: init.headers });
            return new Response(
                JSON.stringify({
                    data: {
                        assetId: "a2",
                        representations: [
                            { representationId: "rep-001", purposes: ["source_original", "download"] },
                            { representationId: "rep-002", purposes: ["editing_proxy"] },
                            { representationId: "rep-003", purposes: ["thumbnail"] },
                        ],
                    },
                }),
                { status: 200 },
            );
        };

        const accessor = makeAccessor(fetchFn);
        const repId = await accessor.findRepresentation("a2", { purpose: "editing_proxy" });

        // Exactly one call
        assert.equal(calls.length, 1, "exactly one fetch call");

        // URL
        assert.ok(
            calls[0].url.endsWith("/v1/assets/a2"),
            `URL should end with /v1/assets/a2, got: ${calls[0].url}`,
        );
        assert.equal(calls[0].method, "GET");

        // Headers
        const headers = calls[0].headers;
        const h = (k) => (headers instanceof Headers ? headers.get(k) : headers[k]);
        assert.equal(h("X-Tenant-Id"), "tenant-test");
        assert.equal(h("X-Correlation-Id"), "corr-test-001");

        // Returns the first matching representationId
        assert.equal(repId, "rep-002");
    });

    it("returns first match when multiple representations share the purpose", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify({
                    data: {
                        representations: [
                            { representationId: "rep-a", purposes: ["thumbnail", "playback"] },
                            { representationId: "rep-b", purposes: ["playback"] },
                        ],
                    },
                }),
                { status: 200 },
            );

        const accessor = makeAccessor(fetchFn);
        const repId = await accessor.findRepresentation("asset-multi", { purpose: "playback" });

        assert.equal(repId, "rep-a", "should return the first match");
    });

    it("returns null when no representation matches the purpose", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify({
                    data: {
                        representations: [
                            { representationId: "rep-x", purposes: ["source_original"] },
                        ],
                    },
                }),
                { status: 200 },
            );

        const accessor = makeAccessor(fetchFn);
        const repId = await accessor.findRepresentation("asset-no-match", { purpose: "thumbnail" });

        assert.equal(repId, null);
    });

    it("returns null when representations array is empty", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify({ data: { representations: [] } }),
                { status: 200 },
            );

        const accessor = makeAccessor(fetchFn);
        const repId = await accessor.findRepresentation("asset-empty", { purpose: "thumbnail" });

        assert.equal(repId, null);
    });

    it("returns null when representations field is absent from data", async () => {
        const fetchFn = async () =>
            new Response(
                JSON.stringify({ data: {} }),
                { status: 200 },
            );

        const accessor = makeAccessor(fetchFn);
        const repId = await accessor.findRepresentation("asset-no-reps", { purpose: "thumbnail" });

        assert.equal(repId, null);
    });

    it("does NOT send a body with the GET request", async () => {
        const calls = [];

        const fetchFn = async (url, init) => {
            calls.push({ body: init.body });
            return new Response(
                JSON.stringify({ data: { representations: [] } }),
                { status: 200 },
            );
        };

        const accessor = makeAccessor(fetchFn);
        await accessor.findRepresentation("asset-nobody", { purpose: "thumbnail" });

        assert.ok(
            calls[0].body === undefined || calls[0].body === null || calls[0].body === "",
            `GET should not have a body, got: ${JSON.stringify(calls[0].body)}`,
        );
    });
});
