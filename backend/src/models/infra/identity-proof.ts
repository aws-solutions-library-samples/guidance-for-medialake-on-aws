/**
 * Signed caller identity for service-to-service calls (signed service identity).
 *
 * TypeScript twin of `shared_utilities.identity_proof` (Python). Every Media Lake API
 * method sits behind the custom REQUEST authorizer, and API Gateway does not verify
 * SigV4 on a CUSTOM-authorized method — so a request's own signature proves nothing to
 * the authorizer. Every service call therefore also carries, in
 * {@link IDENTITY_PROOF_HEADER}, the query string of a presigned
 * `sts:GetCallerIdentity` request. The authorizer forwards it to STS, STS verifies the
 * signature and answers with the caller's role ARN, and the authorizer binds that role
 * (by its tags) to a service identity and, for a pipeline or connector role, a tenant.
 *
 * Audience binding: the presign covers {@link AUDIENCE_HEADER}, whose value is the host
 * the call is sent to. The authorizer supplies the host IT was reached on when it
 * forwards the proof, so a proof minted for one API endpoint fails STS verification at
 * every other.
 *
 * Written against `node:crypto` (AWS SigV4, query-string form) rather than
 * `@smithy/signature-v4`: the output must match the Python minter exactly — same
 * signed headers, same lifetime, same parameter set the authorizer allowlists — and a
 * known-answer test pins both to the same proof (`identity_proof.test.mjs`,
 * `layers/shared-utilities/tests/test_identity_proof.py`). Presigning is local
 * computation: no network call is made here.
 *
 * `backend/src/models/infra/identity-proof.ts` is a byte-identical copy
 * (`test_identity_proof_parity`).
 */

import { createHash, createHmac } from "node:crypto";

/** Request header carrying the presigned `GetCallerIdentity` query string. */
export const IDENTITY_PROOF_HEADER = "X-ML-Identity-Proof";
/** Signed into the presign; its value is the target host (lower-cased). */
export const AUDIENCE_HEADER = "x-ml-audience";
/** Seconds a minted proof stays valid. The authorizer refuses more than 900. */
export const PROOF_TTL_S = 300;
/** A cached proof is replaced this many seconds before it would expire. */
export const REFRESH_MARGIN_S = 60;

const EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";

/** The credential fields a presign needs (an AWS SDK `AwsCredentialIdentity`). */
export interface ProofCredentials {
    accessKeyId: string;
    secretAccessKey: string;
    sessionToken?: string;
}

export interface MintOptions {
    /** The host the call is sent to (see {@link audienceForUrl}). */
    audience: string;
    credentials: ProofCredentials;
    /** STS region to presign for; defaults to AWS_REGION. Any region verifies. */
    region?: string;
    /** Test seam: epoch milliseconds. */
    now?: () => number;
}

/** credentials/audience/region -> cached proof */
const cache = new Map<string, { proof: string; expiresAt: number }>();

/** The audience a call to `url` must carry: its host, lower-cased, without a port. */
export function audienceForUrl(url: string): string {
    let host = "";
    try {
        host = new URL(url).hostname.trim().toLowerCase();
    } catch {
        host = "";
    }
    if (!host) throw new Error(`cannot derive an identity-proof audience from ${url}`);
    return host;
}

/** RFC 3986 encoding, as SigV4 canonicalises a query component. */
function encode(value: string): string {
    return encodeURIComponent(value).replace(
        /[!'()*]/g,
        (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`,
    );
}

function hmac(key: Buffer | string, data: string): Buffer {
    return createHmac("sha256", key).update(data, "utf8").digest();
}

function sha256Hex(data: string): string {
    return createHash("sha256").update(data, "utf8").digest("hex");
}

/** `YYYYMMDDTHHMMSSZ` for an epoch-millisecond instant. */
function amzDate(epochMs: number): string {
    return new Date(Math.floor(epochMs / 1000) * 1000).toISOString().replace(/[-:]|\.\d{3}/g, "");
}

/** A presigned `sts:GetCallerIdentity` query string bound to `audience`. */
export function mintIdentityProof(opts: MintOptions): string {
    const audience = (opts.audience ?? "").trim().toLowerCase();
    if (!audience) throw new Error("audience is required");
    const creds = opts.credentials;
    if (!creds?.accessKeyId || !creds?.secretAccessKey) {
        throw new Error("AWS credentials are unavailable to prove the caller identity");
    }
    const region =
        opts.region || process.env.AWS_REGION || process.env.AWS_DEFAULT_REGION || "us-east-1";
    const now = (opts.now ?? Date.now)();
    const token = creds.sessionToken ?? "";
    const key = [creds.accessKeyId, sha256Hex(token), audience, region].join("\n");
    const hit = cache.get(key);
    if (hit && hit.expiresAt - REFRESH_MARGIN_S * 1000 > now) return hit.proof;

    const date = amzDate(now);
    const day = date.slice(0, 8);
    const scope = `${day}/${region}/sts/aws4_request`;
    const signedHeaders = `host;${AUDIENCE_HEADER}`;
    // Emitted in the same order as botocore's presign so the two minters produce the
    // identical string for identical inputs; the CANONICAL query below is sorted.
    const params: Array<[string, string]> = [
        ["Action", "GetCallerIdentity"],
        ["Version", "2011-06-15"],
        ["X-Amz-Algorithm", "AWS4-HMAC-SHA256"],
        ["X-Amz-Credential", `${creds.accessKeyId}/${scope}`],
        ["X-Amz-Date", date],
        ["X-Amz-Expires", String(PROOF_TTL_S)],
        ["X-Amz-SignedHeaders", signedHeaders],
    ];
    if (token) params.push(["X-Amz-Security-Token", token]);

    const canonicalQuery = params
        .map(([k, v]) => [encode(k), encode(v)] as const)
        .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
        .map(([k, v]) => `${k}=${v}`)
        .join("&");
    const canonicalRequest = [
        "GET",
        "/",
        canonicalQuery,
        `host:sts.${region}.amazonaws.com`,
        `${AUDIENCE_HEADER}:${audience}`,
        "",
        signedHeaders,
        EMPTY_SHA256,
    ].join("\n");
    const stringToSign = ["AWS4-HMAC-SHA256", date, scope, sha256Hex(canonicalRequest)].join("\n");
    const signingKey = hmac(
        hmac(hmac(hmac(`AWS4${creds.secretAccessKey}`, day), region), "sts"),
        "aws4_request",
    );
    const signature = createHmac("sha256", signingKey).update(stringToSign, "utf8").digest("hex");

    const proof = [...params, ["X-Amz-Signature", signature] as [string, string]]
        .map(([k, v]) => `${encode(k)}=${encode(v)}`)
        .join("&");
    if (cache.size > 256) cache.clear(); // credential rotation leaves stale keys behind
    cache.set(key, { proof, expiresAt: now + PROOF_TTL_S * 1000 });
    return proof;
}

/** `{X-ML-Identity-Proof: …}` for a call to `url`. Merge before signing. */
export function identityProofHeaders(
    url: string,
    credentials: ProofCredentials,
    region?: string,
): Record<string, string> {
    return {
        [IDENTITY_PROOF_HEADER]: mintIdentityProof({
            audience: audienceForUrl(url),
            credentials,
            region,
        }),
    };
}

/** Test seam: forget every cached proof. */
export function clearIdentityProofCache(): void {
    cache.clear();
}
