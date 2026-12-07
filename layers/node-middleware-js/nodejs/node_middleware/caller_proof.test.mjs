/**
 * Node calls to Media Lake carry a caller proof (service-caller-proof design,
 * section 8): a presigned sts:GetCallerIdentity URL bound to the API by the
 * signed x-ml-audience header. The presigner is injected; signedFetch passes
 * @smithy/signature-v4.
 */
import { describe, it } from "node:test";
import assert from "node:assert/strict";

const { PROOF_HEADER, callerProofHeaders, _resetCallerProofs } = await import("./caller_proof.ts");

const API = "https://abc123.execute-api.us-east-1.amazonaws.com/v1/assets/a1";

class FakeRequest {
    constructor(init) { Object.assign(this, init); }
}

function fakePresigner(calls) {
    return (region) => ({
        async presign(req, opts) {
            calls.push({ region, req, opts });
            return {
                ...req,
                query: {
                    ...req.query,
                    "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
                    "X-Amz-Credential": `AKIANODE/20261114/${region}/sts/aws4_request`,
                    "X-Amz-SignedHeaders": "host;x-ml-audience",
                    "X-Amz-Security-Token": "a+b/c=",
                    "X-Amz-Signature": "ab12",
                },
            };
        },
    });
}

describe("callerProofHeaders", () => {
    it("presigns GetCallerIdentity for the API's region, bound to the API", async () => {
        _resetCallerProofs();
        const calls = [];
        const h = await callerProofHeaders(API, fakePresigner(calls), FakeRequest, () => 0);
        assert.equal(calls.length, 1);
        const { region, req, opts } = calls[0];
        assert.equal(region, "us-east-1");
        assert.equal(req.method, "GET");
        assert.equal(req.hostname, "sts.us-east-1.amazonaws.com");
        assert.equal(req.path, "/");
        assert.deepEqual(req.query, { Action: "GetCallerIdentity", Version: "2011-06-15" });
        assert.equal(req.headers["x-ml-audience"], "medialake-api:abc123");
        assert.equal(req.headers.host, "sts.us-east-1.amazonaws.com");
        assert.equal(opts.expiresIn, 300);
        const url = new URL(h[PROOF_HEADER]);
        assert.equal(url.origin + url.pathname, "https://sts.us-east-1.amazonaws.com/");
        assert.equal(url.searchParams.get("Action"), "GetCallerIdentity");
        assert.equal(url.searchParams.get("X-Amz-Security-Token"), "a+b/c=");
    });

    it("reuses a proof for 240 s, then makes a new one", async () => {
        _resetCallerProofs();
        const calls = [];
        await callerProofHeaders(API, fakePresigner(calls), FakeRequest, () => 0);
        await callerProofHeaders(API, fakePresigner(calls), FakeRequest, () => 239_000);
        assert.equal(calls.length, 1);
        await callerProofHeaders(API, fakePresigner(calls), FakeRequest, () => 240_000);
        assert.equal(calls.length, 2);
    });

    it("adds nothing for a URL that is not the REST API", async () => {
        _resetCallerProofs();
        const calls = [];
        const h = await callerProofHeaders("https://example.com/x", fakePresigner(calls), FakeRequest);
        assert.deepEqual(h, {});
        assert.equal(calls.length, 0);
    });

    it("sends the call unproven when the proof cannot be made", async () => {
        _resetCallerProofs();
        const failing = () => ({ async presign() { throw new Error("no credentials"); } });
        assert.deepEqual(await callerProofHeaders(API, failing, FakeRequest), {});
    });
});
