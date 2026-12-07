/**
 * The asset owner's provenance-declaration route, as the Models service calls it.
 *
 * A save copies the generated object into the connector-watched intake bucket and
 * lets the connector register it (that registration is what starts the default
 * pipelines). Before the copy, the save DECLARES the stamp for the destination
 * URI here; the registration that later mints that URI records it. See
 * `backend/src/assets/domain/provenance_declarations.py`.
 *
 * AWS SDK imports are allowed in infra/.
 */

import { HttpRequest } from '@smithy/protocol-http';

import type { SaveProducedBy } from '../application/save-generated.js';
import { signPlatformRequest } from './platform-signing.js';
import { ServicePaths, serviceUrl } from './service-urls.js';

const AWS_REGION = process.env.AWS_REGION || 'us-east-1';
/** Same identity every models→internal call uses (`SERVICE#models-api`). */
const SOURCE_SERVICE = 'models-api';

let fetchFn: typeof globalThis.fetch = globalThis.fetch;
/** Test seam. */
export function setFetchForTesting(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}
export function resetFetchForTesting(): void {
    fetchFn = globalThis.fetch;
}

/** Raised when the owner refused or could not record the declaration. */
export class ProvenanceDeclarationError extends Error {
    constructor(
        message: string,
        readonly status: number,
    ) {
        super(message);
        this.name = 'ProvenanceDeclarationError';
    }
}

/**
 * `PUT /assets/provenance-declarations` for one storage URI.
 *
 * Throws {@link ProvenanceDeclarationError} on any non-2xx: the save must not land
 * bytes whose provenance the owner did not accept, or the asset would register
 * with only what the object tags carry.
 */
export async function declareProvenance(params: {
    tenantId: string;
    storageUri: string;
    producedBy: SaveProducedBy;
    /**
     * What the write means: a `version_of` intent makes the
     * registration of these bytes the next version of the named representation.
     */
    intent?: { intent: 'version_of'; assetId: string; representationId: string };
}): Promise<void> {
    const url = new URL(serviceUrl(ServicePaths.ASSETS, 'provenance-declarations'));
    const body = JSON.stringify({
        storageUri: params.storageUri,
        producedBy: params.producedBy,
        ...(params.intent ? { intent: params.intent } : {}),
    });
    const request = new HttpRequest({
        method: 'PUT',
        protocol: url.protocol,
        hostname: url.hostname,
        port: url.port ? Number(url.port) : undefined,
        path: url.pathname,
        headers: {
            host: url.hostname,
            'Content-Type': 'application/json',
            'X-Tenant-ID': params.tenantId,
            // Set BEFORE signing so the signature covers it.
            'X-Source-Service': SOURCE_SERVICE,
        },
        body,
    });
    const signed = await signPlatformRequest(request, AWS_REGION);
    let response: Response;
    try {
        response = await fetchFn(url.toString(), {
            method: 'PUT',
            headers: signed.headers as Record<string, string>,
            body,
        });
    } catch (error) {
        throw new ProvenanceDeclarationError(
            `Asset Service unreachable for provenance declaration: ${(error as Error).message}`,
            0,
        );
    }
    if (!response.ok) {
        const text = await response.text().catch(() => '');
        throw new ProvenanceDeclarationError(
            `Asset Service refused the provenance declaration (${response.status}): ${text.slice(0, 300)}`,
            response.status,
        );
    }
}
