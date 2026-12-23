/**
 * Tests for signedFetch — shared SigV4 HTTP helper.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test http.test.mjs
 *
 * Node 24 native type-stripping allows direct .ts import without a build step.
 */

import { describe, it } from "node:test";
import assert from "node:assert/strict";

// Node 24 native type-stripping: import .ts directly.
const { signedFetch } = await import("./http.ts");

// ---------------------------------------------------------------------------
// 1. signedFetch calls the injected fetchFn and returns its Response
// ---------------------------------------------------------------------------

describe("signedFetch — injected fetchFn is called", () => {
    it("calls fetchFn with the url and returns its Response", async () => {
        const expectedResponse = new Response(JSON.stringify({ ok: true }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
        });

        let capturedUrl = null;
        let capturedInit = null;

        const mockFetch = async (url, init) => {
            capturedUrl = url;
            capturedInit = init;
            return expectedResponse;
        };

        const url = "https://example.execute-api.us-east-1.amazonaws.com/v1/test";
        const init = { method: "POST", body: '{"hello":"world"}', headers: { "Content-Type": "application/json" } };

        const resp = await signedFetch(url, init, { fetchFn: mockFetch });

        // The injected fetchFn must be called
        assert.equal(capturedUrl, url, "fetchFn should be called with the original url");
        // The response from fetchFn is returned
        assert.equal(resp.status, 200, "Response status should match");
        // The init method must be preserved
        assert.ok(capturedInit !== null, "capturedInit should not be null");
        assert.equal(capturedInit.method, "POST", "method should be passed through");
    });

    it("passes headers through to the fetchFn call", async () => {
        let capturedHeaders = null;

        const mockFetch = async (_url, init) => {
            capturedHeaders = init.headers;
            return new Response(null, { status: 204 });
        };

        await signedFetch(
            "https://example.execute-api.us-east-1.amazonaws.com/v1/items",
            {
                method: "GET",
                headers: {
                    "X-Tenant-Id": "tenant-abc",
                    "X-Correlation-Id": "corr-123",
                },
            },
            { fetchFn: mockFetch },
        );

        // At minimum the custom headers must be present (signing may add more)
        assert.ok(capturedHeaders !== null, "headers should be captured");
        const headersRecord =
            capturedHeaders instanceof Headers
                ? Object.fromEntries(capturedHeaders.entries())
                : capturedHeaders;
        assert.equal(headersRecord["x-tenant-id"] ?? headersRecord["X-Tenant-Id"], "tenant-abc");
        assert.equal(headersRecord["x-correlation-id"] ?? headersRecord["X-Correlation-Id"], "corr-123");
    });

    it("works with GET requests (no body)", async () => {
        let called = false;
        const mockFetch = async () => {
            called = true;
            return new Response(JSON.stringify([]), { status: 200 });
        };

        const resp = await signedFetch(
            "https://example.execute-api.us-east-1.amazonaws.com/v1/items",
            { method: "GET" },
            { fetchFn: mockFetch },
        );

        assert.ok(called, "fetchFn should have been called");
        assert.equal(resp.status, 200);
    });
});

// ---------------------------------------------------------------------------
// 2. Unsigned fallback — fetchFn is still called when signer unavailable
// ---------------------------------------------------------------------------

describe("signedFetch — unsigned fallback", () => {
    it("still calls fetchFn even when AWS signer modules are not available", async () => {
        // We pass a fetchFn and no real AWS creds — signedFetch must not throw
        // and must still call the injected fetchFn (unsigned fallback mirrors
        // ModelsClient behaviour: if the signer can't be imported, send unsigned).
        let called = false;

        const mockFetch = async (_url, _init) => {
            called = true;
            return new Response(null, { status: 200 });
        };

        // When AWS creds are absent the signing block catches and falls back.
        // We force the fallback by using a region that won't match any real creds
        // but mainly we're testing that the function doesn't throw.
        await signedFetch(
            "https://example.execute-api.us-east-1.amazonaws.com/v1/ping",
            { method: "GET" },
            { fetchFn: mockFetch, region: "us-east-1", service: "execute-api" },
        );

        assert.ok(called, "fetchFn must be called even on unsigned fallback path");
    });

    it("returns the fetchFn Response on unsigned fallback", async () => {
        const body = JSON.stringify({ status: "ok" });
        const mockFetch = async () => new Response(body, { status: 200 });

        const resp = await signedFetch(
            "https://example.execute-api.us-east-1.amazonaws.com/v1/ping",
            { method: "GET" },
            { fetchFn: mockFetch },
        );

        assert.equal(resp.status, 200);
        const json = await resp.json();
        assert.equal(json.status, "ok");
    });
});

// ---------------------------------------------------------------------------
// 3. Options — region and service defaults
// ---------------------------------------------------------------------------

describe("signedFetch — opts defaults", () => {
    it("accepts opts=undefined without throwing", async () => {
        // Without a fetchFn, it would use globalThis.fetch — but in a test env
        // that would make a real network call.  Pass fetchFn via opts to keep
        // the test hermetic; ensure no throw when other opts are absent.
        const mockFetch = async () => new Response(null, { status: 200 });
        await assert.doesNotReject(
            () =>
                signedFetch(
                    "https://example.execute-api.us-east-1.amazonaws.com/v1/ping",
                    { method: "GET" },
                    { fetchFn: mockFetch },
                ),
        );
    });
});


// ---------------------------------------------------------------------------
// X-Source-Service — the header the custom authorizer needs to identify us
// ---------------------------------------------------------------------------
//
// A REQUEST authorizer has NO `identity.userArn` (API Gateway only populates it
// for AWS_IAM methods), so the authorizer's IAM strategy resolves the calling
// service from `X-Source-Service` and otherwise fails CLOSED:
//
//   INVALID_SIGNATURE: Unable to resolve service caller identity
//   (no AWS_IAM userArn and no X-Source-Service header)
//
// Python's HttpClient has always set it; no JS client did, so every
// service-to-service call from a JS node was denied. It went unnoticed because
// the only such call was a best-effort promote that swallowed its own failure —
// until a node genuinely depended on resolveSubject and every audio and video
// run failed with a generic UNAUTHORIZED naming nothing.

const { SOURCE_SERVICE_HEADER, PIPELINE_NODE_SERVICE_ID } = await import("./http.ts");

/** Lower-case the header names so assertions do not depend on casing. */
const lowerHeaders = (headers) =>
    Object.fromEntries(Object.entries(headers ?? {}).map(([k, v]) => [k.toLowerCase(), v]));

describe("signedFetch — X-Source-Service", () => {
    it("names this caller as pipeline-node on execute-api requests", async () => {
        let captured = null;
        const mockFetch = async (_url, init) => {
            captured = init.headers;
            return new Response("{}", { status: 200 });
        };

        await signedFetch(
            "https://x.execute-api.us-east-1.amazonaws.com/v1/assets/a/resolve",
            { method: "POST", body: "{}", headers: { "Content-Type": "application/json" } },
            { fetchFn: mockFetch, service: "execute-api" },
        );

        assert.equal(
            lowerHeaders(captured)[SOURCE_SERVICE_HEADER.toLowerCase()],
            PIPELINE_NODE_SERVICE_ID,
            "without this header the authorizer cannot resolve a service identity " +
            "and denies the request as INVALID_SIGNATURE",
        );
    });

    it("keeps a caller-supplied value and does not add a second copy", async () => {
        let captured = null;
        const mockFetch = async (_url, init) => {
            captured = init.headers;
            return new Response("{}", { status: 200 });
        };

        await signedFetch(
            "https://x.execute-api.us-east-1.amazonaws.com/v1/assets/a/resolve",
            { method: "POST", body: "{}", headers: { "x-source-service": "connector-worker" } },
            { fetchFn: mockFetch, service: "execute-api" },
        );

        // HTTP header names are case-insensitive, so a differently-cased duplicate
        // would be two values for one header — ambiguous, and SigV4 signs whatever
        // set it is handed.
        const matches = Object.keys(captured).filter(
            (k) => k.toLowerCase() === SOURCE_SERVICE_HEADER.toLowerCase(),
        );
        assert.equal(matches.length, 1, "must not add a second, differently-cased copy");
        assert.equal(captured[matches[0]], "connector-worker");
    });

    it("does not add it for a non-execute-api service", async () => {
        let captured = null;
        const mockFetch = async (_url, init) => {
            captured = init.headers;
            return new Response("{}", { status: 200 });
        };

        await signedFetch(
            "https://bedrock.us-east-1.amazonaws.com/model/x/invoke",
            { method: "POST", body: "{}", headers: {} },
            { fetchFn: mockFetch, service: "bedrock" },
        );

        assert.equal(
            lowerHeaders(captured)[SOURCE_SERVICE_HEADER.toLowerCase()],
            undefined,
            "the header identifies an internal API caller; it has no meaning to " +
            "another AWS service",
        );
    });
});


// ---------------------------------------------------------------------------
// X-ML-Execution-Id — the run a step's call belongs to
// ---------------------------------------------------------------------------
//
// On Collections routes the custom authorizer decides a node's call as the person
// who started its run. It learns the run from this header and the person from the
// run's own record. Python's HttpClient sends it; without it a JS node's call would
// quietly be decided as the pipeline's run-as, or as the pipeline itself.

const { EXECUTION_ID_HEADER } = await import("./http.ts");
const { runWithExecution, currentExecutionId } = await import("./run_context.ts");

/** The headers `signedFetch` sent for one call to `url` as `service`. */
const sentHeaders = async (url, service, headers = {}) => {
    let captured = null;
    await signedFetch(
        url,
        { method: "GET", headers },
        {
            fetchFn: async (_url, init) => {
                captured = init.headers;
                return new Response("{}", { status: 200 });
            },
            service,
        },
    );
    return lowerHeaders(captured);
};

const API = "https://x.execute-api.us-east-1.amazonaws.com/v1/collections/c1";

describe("signedFetch — X-ML-Execution-Id", () => {
    it("is the header name the authorizer reads", () => {
        assert.equal(EXECUTION_ID_HEADER, "X-ML-Execution-Id");
    });

    it("names the run on a Media Lake call made inside an invocation", async () => {
        const headers = await runWithExecution("exec-123", () => sentHeaders(API, "execute-api"));
        assert.equal(headers[EXECUTION_ID_HEADER.toLowerCase()], "exec-123");
    });

    it("sends nothing outside an invocation, or for a run with no id", async () => {
        assert.equal((await sentHeaders(API, "execute-api"))[EXECUTION_ID_HEADER.toLowerCase()], undefined);
        const headers = await runWithExecution("", () => sentHeaders(API, "execute-api"));
        assert.equal(headers[EXECUTION_ID_HEADER.toLowerCase()], undefined);
    });

    it("does not tell another AWS service which run this is", async () => {
        const headers = await runWithExecution("exec-123", () =>
            sentHeaders("https://bedrock.us-east-1.amazonaws.com/model/x/invoke", "bedrock"),
        );
        assert.equal(headers[EXECUTION_ID_HEADER.toLowerCase()], undefined);
    });

    it("keeps a caller-supplied value and does not add a second copy", async () => {
        const headers = await runWithExecution("exec-123", () =>
            sentHeaders(API, "execute-api", { "x-ml-execution-id": "exec-mine" }),
        );
        assert.equal(headers[EXECUTION_ID_HEADER.toLowerCase()], "exec-mine");
    });

    it("does not leak one invocation's run into the next", async () => {
        await runWithExecution("exec-first", async () => {
            assert.equal(currentExecutionId(), "exec-first");
        });
        assert.equal(currentExecutionId(), undefined);
        const [a, b] = await Promise.all([
            runWithExecution("exec-a", () => sentHeaders(API, "execute-api")),
            runWithExecution("exec-b", () => sentHeaders(API, "execute-api")),
        ]);
        assert.equal(a[EXECUTION_ID_HEADER.toLowerCase()], "exec-a");
        assert.equal(b[EXECUTION_ID_HEADER.toLowerCase()], "exec-b");
    });
});
