/**
 * Single-use callback URLs from the webhooks service, for providers that can push a
 * completion (fal's `fal_webhook`, Higgsfield's and AudioShake's webhooks).
 *
 * `POST /webhooks/callbacks` over SigV4 as `models-api` (capability
 * `webhooks.callbacks:create`, nothing else in webhooks). The endpoint the call mints:
 *
 * - resumes exactly ONE job — `jobId` and the tenant come from the endpoint record,
 *   never from the provider's body;
 * - is verified with the provider's own signature where it signs (fal: ED25519
 *   against fal's JWKS, optionally pinned to the tenant's fal user id), and is
 *   URL-only where it cannot (Higgsfield, AudioShake);
 * - expires with the job, and accepts one delivery (a retry gets the original 202).
 *
 * Best-effort by design: a callback only WAKES the job early. If minting fails the job
 * is submitted without one and the worker's polling finishes it — so every failure
 * here is logged and swallowed, never thrown into the job.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { HttpRequest } from '@smithy/protocol-http';
import { signPlatformRequest } from './platform-signing.js';
import { ServicePaths, serviceUrl } from './service-urls.js';

const logger = new Logger({ serviceName: 'models-webhook-callbacks' });

/** The completion source the Models wake worker subscribes to. */
export const MODELS_CALLBACK_SOURCE = 'media-lake.models';

const MIN_TTL_SECONDS = 60;
const MAX_TTL_SECONDS = 7 * 86400;

/** Injectable for tests. */
let fetchFn: typeof globalThis.fetch = globalThis.fetch;
export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}
export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
}

/** Injectable signer factory for tests (real SigV4 needs credentials). */
let signRequest: (request: HttpRequest) => Promise<{ headers: Record<string, string> }> = async (
    request,
) => {
    // Identity proof + SigV4: the authorizer binds this Lambda's role to models-api.
    const signed = await signPlatformRequest(request, process.env.AWS_REGION || 'us-east-1');
    return { headers: signed.headers as Record<string, string> };
};
export function _setSigner(fn: typeof signRequest): void {
    signRequest = fn;
}

export interface MintCallbackArgs {
    tenantId: string;
    jobId: string;
    ttlSeconds: number;
    /**
     * Who will call back, which decides how the URL is verified: `fal` signs its
     * deliveries (ED25519, checked against fal's JWKS); `higgsfield` cannot sign, so
     * its callback is URL-only — the unguessable single-use id is the capability, and
     * the wake worker re-polls the provider rather than trusting the body.
     *
     * `audioshake` is URL-only for the same reason: its webhooks are unsigned. It POSTs
     * the whole Task object, whose id is `id` rather than `request_id`, so the webhooks
     * service is told the sender and maps the task id to `request_id` — the field the
     * wake worker compares with the task id on the job's handle. The body is never
     * trusted beyond that. A multi-target task delivers once per target: the first
     * delivery wakes the job and later ones get the original 202, which is fine
     * because the worker also polls the task every 20 seconds.
     */
    provider: 'fal' | 'higgsfield' | 'audioshake';
    /** fal user id the tenant's key belongs to, when known. */
    expectedUserId?: string | null;
}

/** Mint a callback URL. Returns `null` (never throws) when one cannot be had. */
export async function mintJobCallback(args: MintCallbackArgs): Promise<string | null> {
    if ((process.env.MODELS_PROVIDER_CALLBACKS ?? 'true').toLowerCase() === 'false') {
        return null;
    }
    let url: URL;
    try {
        url = new URL(serviceUrl(ServicePaths.WEBHOOKS, 'callbacks'));
    } catch (error) {
        logger.warn('No platform API base URL; submitting without a callback', {
            error: String(error),
        });
        return null;
    }
    const ttl = Math.max(MIN_TTL_SECONDS, Math.min(Math.round(args.ttlSeconds), MAX_TTL_SECONDS));
    const body = JSON.stringify({
        eventSource: MODELS_CALLBACK_SOURCE,
        jobId: args.jobId,
        expiresInSeconds: ttl,
        ...(args.provider === 'fal' ? { providerVerifier: 'fal' } : {}),
        ...(args.provider === 'fal' && args.expectedUserId
            ? { expectedUserId: args.expectedUserId }
            : {}),
        // Only for the sender whose delivery needs its own field mapping, so the fal and
        // Higgsfield mint bodies stay exactly what a webhooks service without it accepts.
        ...(args.provider === 'audioshake' ? { provider: 'audioshake' } : {}),
        description: `${args.provider} callback for models job ${args.jobId}`,
    });
    const request = new HttpRequest({
        method: 'POST',
        protocol: url.protocol,
        hostname: url.hostname,
        port: url.port ? Number(url.port) : undefined,
        path: url.pathname,
        headers: {
            'Content-Type': 'application/json',
            host: url.hostname,
            // Same authorizer contract as the models→assets/prompts calls.
            'X-Source-Service': 'models-api',
            'X-Tenant-ID': args.tenantId,
        },
        body,
    });
    try {
        const signed = await signRequest(request);
        const response = await fetchFn(url.toString(), {
            method: 'POST',
            headers: signed.headers,
            body,
        });
        if (!response.ok) {
            logger.warn('Webhook callback mint refused; polling only', {
                jobId: args.jobId,
                status: response.status,
            });
            return null;
        }
        const envelope = (await response.json()) as {
            data?: { url?: unknown };
            url?: unknown;
        };
        const minted = (envelope.data ?? envelope).url;
        return typeof minted === 'string' && minted.startsWith('https://') ? minted : null;
    } catch (error) {
        logger.warn('Webhook callback mint failed; polling only', {
            jobId: args.jobId,
            error: String(error),
        });
        return null;
    }
}
