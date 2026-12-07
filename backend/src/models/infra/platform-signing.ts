/**
 * The one way the Models Service signs a call to the Media Lake API
 * (signed service identity).
 *
 * A service-to-service request carries two proofs and a signature:
 *
 * 1. a verifiable caller identity — `X-ML-Identity-Proof`, a presigned
 *    `sts:GetCallerIdentity` the custom authorizer redeems at STS for this Lambda's
 *    role, which its tags bind to `models-api` (see `identity-proof.ts`);
 *    The caller proof (`X-ML-Caller-Proof`, `caller-proof.ts`) is added too, so the
 *    authorizer can pin the role for the services it binds;
 * 2. a SigV4 `Authorization` header for `execute-api`. API Gateway does not verify it
 *    on CUSTOM-authorized methods, but it routes the request to the authorizer's IAM
 *    strategy and keeps the request valid if a method is ever switched to AWS_IAM.
 *
 * `X-Source-Service` is no longer an identity: it only selects among the ids the
 * signed role is bound to. Every identity header (`X-Source-Service`, `X-Tenant-ID`)
 * must already be on the request; the proof is added here, BEFORE signing, so it sits
 * inside `SignedHeaders` with them.
 */

import { Sha256 } from '@aws-crypto/sha256-js';
import { defaultProvider } from '@aws-sdk/credential-provider-node';
import type { HttpRequest } from '@smithy/protocol-http';
import { SignatureV4 } from '@smithy/signature-v4';
import { addCallerProof } from './caller-proof';
import { IDENTITY_PROOF_HEADER, mintIdentityProof } from './identity-proof.js';

/** Memoized by the SDK: resolves the Lambda role's credentials and refreshes them. */
const credentialProvider = defaultProvider();

/**
 * Attach the identity proof to `request`, then SigV4-sign it for `execute-api`.
 *
 * @param request - the request to sign; its `hostname` is the proof's audience
 * @param region - the `execute-api` signing region (and the STS region presigned for)
 * @returns the signed request (callers send its `headers`)
 */
export async function signPlatformRequest(
    request: HttpRequest,
    region: string,
): Promise<{ headers: Record<string, string> }> {
    const credentials = await credentialProvider();
    request.headers[IDENTITY_PROOF_HEADER] = mintIdentityProof({
        audience: request.hostname,
        credentials,
        region,
    });
    // And the caller proof (`X-ML-Caller-Proof`), which the authorizer requires from
    // models-api once its proofs are enforced. Both are made from the same role.
    await addCallerProof(request);
    const signer = new SignatureV4({
        service: 'execute-api',
        region,
        credentials,
        sha256: Sha256,
    });
    return signer.sign(request);
}
