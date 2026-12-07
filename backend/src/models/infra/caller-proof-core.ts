/**
 * Caller proof for node calls to the Media Lake API (service-caller-proof
 * design, section 8). Mirrors `shared_utilities.caller_proof` on the Python side.
 *
 * A proof is a presigned `sts:GetCallerIdentity` URL made with this node's own
 * credentials, signing one extra header, `x-ml-audience: medialake-api:{restApiId}`,
 * so it cannot be replayed against another API. The custom authorizer sends it to
 * STS, learns the pipeline role, and takes the call's tenant from that role's
 * `IntegrationTenantId` tag. One proof is reused for 240 s (it is valid for 300 s).
 */

export const PROOF_HEADER = "X-ML-Caller-Proof";
export const AUDIENCE_HEADER = "x-ml-audience";
const EXPIRES_SECONDS = 300;
const REUSE_MS = 240_000;

/** What `@smithy/signature-v4`'s `SignatureV4#presign` needs here. */
export interface Presigner {
    presign(request: unknown, options: { expiresIn: number }): Promise<{ query?: Record<string, unknown> }>;
}
type PresignerFor = (region: string) => Presigner;
type RequestCtor = new (init: Record<string, unknown>) => unknown;

const _proofs = new Map<string, { url: string; madeAt: number }>();

/** Test hook: forget every cached proof. */
export function _resetCallerProofs(): void {
    _proofs.clear();
}

function _apiOf(url: string): { apiId: string; region: string } | null {
    let host: string;
    try {
        host = new URL(url).hostname;
    } catch {
        return null;
    }
    const marker = ".execute-api.";
    const at = host.indexOf(marker);
    if (at <= 0) return null;
    const region = host.slice(at + marker.length).split(".")[0];
    return region ? { apiId: host.slice(0, at), region } : null;
}

/**
 * `{ "X-ML-Caller-Proof": url }` for a call to the REST API in `url`, else `{}`.
 *
 * A proof that cannot be made leaves the call unproven rather than failing it:
 * the authorizer counts an unproven call, or refuses it once proofs are required.
 */
export async function callerProofHeaders(
    url: string,
    presignerFor: PresignerFor,
    HttpRequestCtor: RequestCtor,
    now: () => number = Date.now,
): Promise<Record<string, string>> {
    const api = _apiOf(url);
    if (!api) return {};
    const key = `${api.apiId}|${api.region}`;
    const cached = _proofs.get(key);
    if (cached && now() - cached.madeAt < REUSE_MS) return { [PROOF_HEADER]: cached.url };
    try {
        const host = `sts.${api.region}.amazonaws.com`;
        const request = new HttpRequestCtor({
            method: "GET",
            protocol: "https:",
            hostname: host,
            path: "/",
            query: { Action: "GetCallerIdentity", Version: "2011-06-15" },
            headers: { host, [AUDIENCE_HEADER]: `medialake-api:${api.apiId}` },
        });
        const signed = await presignerFor(api.region).presign(request, { expiresIn: EXPIRES_SECONDS });
        const query = new URLSearchParams();
        for (const [k, v] of Object.entries(signed.query ?? {})) {
            for (const item of Array.isArray(v) ? v : [v]) query.append(k, String(item));
        }
        const proof = `https://${host}/?${query.toString()}`;
        _proofs.set(key, { url: proof, madeAt: now() });
        return { [PROOF_HEADER]: proof };
    } catch {
        return {};
    }
}
