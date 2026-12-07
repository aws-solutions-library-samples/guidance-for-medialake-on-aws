/**
 * Adds the caller proof to a models-service call before it is SigV4-signed
 * (service-caller-proof design, section 9). The custom authorizer runs the proof
 * against STS and accepts the models-api identity only from a role the deploy
 * tagged as a platform caller. `caller-proof-core.ts` is a copy of the node
 * middleware's module; a test keeps them equal.
 */
import { Sha256 } from '@aws-crypto/sha256-js';
import { defaultProvider } from '@aws-sdk/credential-provider-node';
import { HttpRequest } from '@smithy/protocol-http';
import { SignatureV4 } from '@smithy/signature-v4';

import { callerProofHeaders } from './caller-proof-core';

const credentials = defaultProvider();

/** Put `X-ML-Caller-Proof` on `request` (the Media Lake API only); never throws. */
export async function addCallerProof(request: HttpRequest): Promise<void> {
    const url = `${request.protocol}//${request.hostname}${request.path}`;
    const proof = await callerProofHeaders(
        url,
        (region) => new SignatureV4({ service: 'sts', region, credentials, sha256: Sha256 }),
        HttpRequest as never,
    );
    Object.assign(request.headers, proof);
}
