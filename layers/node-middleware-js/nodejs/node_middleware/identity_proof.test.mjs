// identity_proof.ts — the signed caller identity a JS node's service call carries.
//
// The load-bearing test is the known answer: for fixed credentials, time, audience and
// region, this minter must produce EXACTLY the proof botocore's presign produces (the
// Python minter, `shared_utilities.identity_proof`, which
// layers/shared-utilities/tests/test_identity_proof.py pins to the same constant and
// checks against a hand-written STS signature). Any drift — another signed header,
// another encoding, another lifetime — is a proof the authorizer cannot redeem.

import { test } from "node:test";
import assert from "node:assert/strict";

import {
    AUDIENCE_HEADER,
    IDENTITY_PROOF_HEADER,
    PROOF_TTL_S,
    REFRESH_MARGIN_S,
    audienceForUrl,
    clearIdentityProofCache,
    identityProofHeaders,
    mintIdentityProof,
} from "./identity_proof.ts";

const CREDS = {
    accessKeyId: "AKIAIOSFODNN7EXAMPLE",
    secretAccessKey: "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    sessionToken: "FwoGZXIvYXdzEJr//////////wEaDOEXAMPLE+TOKEN/=",
};
const AUDIENCE = "abc123.execute-api.us-east-1.amazonaws.com";
const AT = Date.UTC(2026, 9, 7, 12, 34, 56); // 2026-10-07T12:34:56Z

// botocore 1.43 SigV4QueryAuth, same inputs (see test_identity_proof.py).
const KNOWN_ANSWER =
    "Action=GetCallerIdentity&Version=2011-06-15&X-Amz-Algorithm=AWS4-HMAC-SHA256" +
    "&X-Amz-Credential=AKIAIOSFODNN7EXAMPLE%2F20261007%2Fus-east-1%2Fsts%2Faws4_request" +
    "&X-Amz-Date=20261007T123456Z&X-Amz-Expires=300&X-Amz-SignedHeaders=host%3Bx-ml-audience" +
    "&X-Amz-Security-Token=FwoGZXIvYXdzEJr%2F%2F%2F%2F%2F%2F%2F%2F%2F%2FwEaDOEXAMPLE%2BTOKEN%2F%3D" +
    "&X-Amz-Signature=d719e82a6e2c91d5dda2b73c47310798afa9de8622f9051b6d141a7eb88fe69a";

function params(proof) {
    return Object.fromEntries(new URLSearchParams(proof));
}

test("matches botocore's presign byte for byte", () => {
    clearIdentityProofCache();
    const proof = mintIdentityProof({
        audience: AUDIENCE,
        credentials: CREDS,
        region: "us-east-1",
        now: () => AT,
    });
    assert.equal(proof, KNOWN_ANSWER);
});

test("another audience is another signature", () => {
    clearIdentityProofCache();
    const a = params(mintIdentityProof({ audience: AUDIENCE, credentials: CREDS, region: "us-east-1", now: () => AT }));
    const b = params(
        mintIdentityProof({
            audience: "other.execute-api.us-east-1.amazonaws.com",
            credentials: CREDS,
            region: "us-east-1",
            now: () => AT,
        }),
    );
    assert.equal(a["X-Amz-Date"], b["X-Amz-Date"]);
    assert.notEqual(a["X-Amz-Signature"], b["X-Amz-Signature"]);
});

test("signs exactly host and the audience, short-lived, scoped to sts", () => {
    clearIdentityProofCache();
    const p = params(mintIdentityProof({ audience: AUDIENCE, credentials: CREDS, region: "eu-west-1" }));
    assert.equal(p.Action, "GetCallerIdentity");
    assert.equal(p["X-Amz-SignedHeaders"], `host;${AUDIENCE_HEADER}`);
    assert.equal(Number(p["X-Amz-Expires"]), PROOF_TTL_S);
    assert.match(p["X-Amz-Credential"], /^AKIAIOSFODNN7EXAMPLE\/\d{8}\/eu-west-1\/sts\/aws4_request$/);
    assert.equal(p["X-Amz-Security-Token"], CREDS.sessionToken);
});

test("no session token, no token parameter", () => {
    clearIdentityProofCache();
    const p = params(
        mintIdentityProof({
            audience: AUDIENCE,
            credentials: { accessKeyId: CREDS.accessKeyId, secretAccessKey: CREDS.secretAccessKey },
        }),
    );
    assert.equal(p["X-Amz-Security-Token"], undefined);
});

test("cached until the refresh margin, then re-minted", () => {
    clearIdentityProofCache();
    let now = AT;
    const first = mintIdentityProof({ audience: AUDIENCE, credentials: CREDS, region: "us-east-1", now: () => now });
    now += (PROOF_TTL_S - REFRESH_MARGIN_S - 1) * 1000;
    assert.equal(
        mintIdentityProof({ audience: AUDIENCE, credentials: CREDS, region: "us-east-1", now: () => now }),
        first,
    );
    now += 2000;
    const fresh = mintIdentityProof({ audience: AUDIENCE, credentials: CREDS, region: "us-east-1", now: () => now });
    assert.notEqual(fresh, first);
    assert.notEqual(params(fresh)["X-Amz-Date"], params(first)["X-Amz-Date"]);
});

test("the audience is the host, lower-cased, without a port", () => {
    assert.equal(audienceForUrl(`https://${AUDIENCE.toUpperCase()}:443/v1/x?y=1`), AUDIENCE);
    assert.throws(() => audienceForUrl("/v1/x"));
});

test("an empty audience or missing credentials is refused", () => {
    assert.throws(() => mintIdentityProof({ audience: " ", credentials: CREDS }), /audience/);
    assert.throws(
        () => mintIdentityProof({ audience: AUDIENCE, credentials: { accessKeyId: "", secretAccessKey: "" } }),
        /credentials/,
    );
});

test("identityProofHeaders names the header and targets the URL's host", () => {
    clearIdentityProofCache();
    const headers = identityProofHeaders(`https://${AUDIENCE}/v1/assets`, CREDS, "us-east-1");
    assert.deepEqual(Object.keys(headers), [IDENTITY_PROOF_HEADER]);
    assert.equal(params(headers[IDENTITY_PROOF_HEADER]).Action, "GetCallerIdentity");
});
