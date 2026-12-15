/**
 * Infrastructure adapter for the Asset Service — resolves an asset reference to
 * a fetchable signed URL for a provider to download.
 *
 * This is the ONLY place the Models Service talks to the Asset Service, and the
 * only thing it asks for is `POST /assets/{id}/resolve` — the capability
 * resolver that already serves the pipeline nodes (`analyze-image` resolves the
 * very same way through the node middleware). The Models Service does NOT grow
 * its own representation logic: purposes, availability, archived-vs-absent, and
 * signing all stay owned by the Asset Service, and this adapter just carries the
 * ordered `accepts` preference across the wire.
 *
 * Why this exists: `MediaRef` historically required the caller to supply a
 * presigned URL (`kind: "url"`), which forces every caller — the interface agent
 * in particular — to know how to resolve a representation and mint a URL. The
 * Models Service is the one party that knows what the model needs (a small
 * displayable proxy beats a 42 GB master), so it accepts `kind: "asset"` and
 * resolves here, defaulting `accepts` per modality and letting the caller
 * override it.
 *
 * Resolution happens inside `executeInvocation`, which the async job worker
 * shares — so for async jobs the URL is minted at DEQUEUE time, not enqueue
 * time, and cannot expire while the job waits in the queue.
 *
 * Authenticated with IAM SigV4, same as the models→prompts call.
 */

import { HttpRequest } from '@smithy/protocol-http';
import { signPlatformRequest } from './platform-signing.js';
import { ServicePaths, serviceUrl } from './service-urls.js';
import {
    SafeFetchError,
    UNTRUSTED_IMAGE_CONTENT_TYPES,
    UNTRUSTED_IMAGE_MAX_BYTES,
    UNTRUSTED_MEDIA_TIMEOUT_MS,
    safeDownload,
} from './safe-fetch.js';

/** Ordered purpose preference per modality, used when the caller sends none.
 *
 * `proxy/viewing` first everywhere: it is the displayable rendition the ingest
 * pipelines produce, sized for delivery — which is also what a provider with a
 * request-size cap wants. The ingested original is the fallback, not the
 * default, so a caller never ships a camera master to a vision model by
 * accident. Callers with a real reason (a transform that must read the source)
 * override `accepts` explicitly.
 *
 * Audio is the one exception: `proxy/audio`, the 128 kbps full-mix MP3, comes
 * first. On a video the viewing proxy is the up-to-8 Mbps MP4 — picture an audio
 * model cannot use, often more than ten times the size — and on an audio asset
 * the same MP3 is both, so the answer there does not change.
 */
const DEFAULT_ACCEPTS: Record<string, readonly string[]> = {
    image: ['proxy/viewing', 'source/original'],
    video: ['proxy/viewing', 'source/original'],
    audio: ['proxy/audio', 'proxy/viewing', 'source/original'],
    document: ['proxy/viewing', 'source/original'],
};

/**
 * The asset (or an acceptable representation of it) cannot be resolved.
 *
 * One error class with the Asset Service's own decision carried in `code`,
 * because the caller-actionable distinctions are the service's, not ours:
 * `ASSET_RESOLVE_ARCHIVED` means the bytes exist and the fix is a restore;
 * `REPRESENTATION_UNAVAILABLE` means nothing satisfies the request. Registered
 * in error-outcome's BY_NAME so both transports classify it identically.
 */
export class AssetResolveError extends Error {
    public readonly code: string;
    public readonly statusCode: number;
    public readonly details: Record<string, unknown>;

    constructor(
        assetId: string,
        code: string,
        statusCode: number,
        message: string,
        details: Record<string, unknown> = {},
    ) {
        super(`Asset '${assetId}' could not be resolved for model input: ${message}`);
        this.name = 'AssetResolveError';
        this.code = code;
        this.statusCode = statusCode;
        this.details = { assetId, ...details };
    }
}

interface ResolveEnvelope {
    data?: {
        representationId?: string;
        purpose?: string;
        primaryComponentId?: string;
        /**
         * Shipped with producer-declared keys: the Asset Service's resolve route
         * excludes `components` from case conversion, so these are snake_case.
         */
        components?: Array<{
            component_id?: string;
            location?: {
                signed_url?: string;
                uri?: string;
                delivery?: string;
            } | null;
        }>;
    };
    error?: { code?: string; message?: string; [key: string]: unknown };
}

/**
 * Presign an `s3://` URI with this service's own credentials.
 *
 * A managed representation resolves to a CloudFront URL that only works with the
 * caller's tenant media cookie; a server-side download has no cookie and gets a
 * 403 — found live here exactly as the `analyze-image` node found it before us
 * (its `_fetchable_url` does this same swap, and `presign-url` exists as a node
 * for the same reason). The IAM read this depends on is the deployment-scoped
 * media grant the async worker already carries.
 */
export async function presignS3Uri(
    uri: string | undefined | null,
    expiresInSeconds = 900,
): Promise<string | null> {
    if (!uri || !uri.startsWith('s3://')) return null;
    const rest = uri.slice('s3://'.length);
    const slash = rest.indexOf('/');
    if (slash <= 0) return null;
    const bucket = rest.slice(0, slash);
    const key = rest.slice(slash + 1);
    const { S3Client, GetObjectCommand } = await import('@aws-sdk/client-s3');
    const { getSignedUrl } = await import('@aws-sdk/s3-request-presigner');
    const client = new S3Client({ region: process.env.AWS_REGION || 'us-east-1' });
    // 15 minutes by default: resolution happens inside executeInvocation (dequeue
    // time for a queued job), so the URL only has to outlive one provider
    // download. A provider that downloads on ITS OWN schedule (a TwelveLabs async
    // task sits in the provider's queue before it fetches) passes a longer expiry.
    return getSignedUrl(client, new GetObjectCommand({ Bucket: bucket, Key: key }), {
        expiresIn: expiresInSeconds,
    });
}

/**
 * Resolve an asset reference to a provider-fetchable signed URL.
 *
 * @param assetId - the asset to resolve
 * @param mediaType - the part's declared modality; selects the default `accepts`
 * @param accepts - caller-supplied ordered purpose preference; overrides the default
 * @param tenantId - the INVOCATION's tenant, forwarded so resolution is tenant-scoped
 * @returns the signed URL of the resolved representation's primary component
 * @throws {AssetResolveError} carrying the Asset Service's own decision code
 */
export async function resolveAssetUrl(args: {
    assetId: string;
    mediaType: string;
    accepts?: readonly string[];
    tenantId?: string;
}): Promise<string> {
    const { assetId, mediaType, tenantId } = args;
    const accepts =
        args.accepts && args.accepts.length > 0
            ? args.accepts
            : (DEFAULT_ACCEPTS[mediaType] ?? DEFAULT_ACCEPTS.image);

    const region = process.env.AWS_REGION || 'us-east-1';
    const url = new URL(
        serviceUrl(ServicePaths.ASSETS, `${encodeURIComponent(assetId)}/resolve`),
    );
    const body = JSON.stringify({ accepts, sign: true });

    const request = new HttpRequest({
        method: 'POST',
        protocol: url.protocol,
        hostname: url.hostname,
        port: url.port ? Number(url.port) : undefined,
        path: url.pathname,
        query: Object.fromEntries(url.searchParams),
        headers: {
            'Content-Type': 'application/json',
            host: url.hostname,
            // Same authorizer contract as the models→prompts call: the signed
            // identity proof names the caller, X-Source-Service selects its
            // `models-api` id, and X-Tenant-ID scopes the lookup to the invoking
            // tenant. Set before signing so both are covered by the signature.
            'X-Source-Service': 'models-api',
            ...(tenantId ? { 'X-Tenant-ID': tenantId } : {}),
        },
        body,
    });

    const signed = await signPlatformRequest(request, region);

    const response = await fetch(url.toString(), {
        method: 'POST',
        headers: signed.headers as Record<string, string>,
        body,
    });

    let envelope: ResolveEnvelope = {};
    try {
        envelope = (await response.json()) as ResolveEnvelope;
    } catch {
        // Non-JSON body (gateway-level failure); the status alone decides below.
    }

    if (!response.ok) {
        const err = envelope.error ?? {};
        throw new AssetResolveError(
            assetId,
            typeof err.code === 'string' && err.code ? err.code : 'ASSET_RESOLVE_FAILED',
            response.status,
            typeof err.message === 'string' && err.message
                ? err.message
                : `Asset Service answered ${response.status}`,
            { accepts: [...accepts] },
        );
    }

    const data = envelope.data ?? {};
    const components = data.components ?? [];
    // `components` is always a list and `primaryComponentId` names the entry
    // point, so we never pick by position.
    const primary =
        components.find((c) => c.component_id === data.primaryComponentId) ?? components[0];
    const location = primary?.location ?? undefined;
    let signedUrl = location?.signed_url;

    // A managed representation is delivered via cookie-gated CloudFront, which a
    // server-side fetch cannot use. Presign the underlying object instead —
    // the same swap the analyze-image node performs for the same 403.
    if (location?.delivery === 'cloudfront') {
        signedUrl = (await presignS3Uri(location.uri)) ?? signedUrl;
    }

    if (!signedUrl) {
        throw new AssetResolveError(
            assetId,
            'ASSET_RESOLVE_NO_URL',
            502,
            `resolved ${data.purpose ?? 'a representation'} but no signed URL was returned`,
            { accepts: [...accepts], representationId: data.representationId },
        );
    }
    return signedUrl;
}

/** A request's source-image reference, as carried on image and video job payloads. */
export interface InputImageRef {
    kind?: string;
    assetId?: string;
    accepts?: readonly string[];
    url?: string;
}

/**
 * Read the bytes of a request's source image, resolving an asset ref at dequeue.
 *
 * Providers that fetch media themselves cannot reach a Media Lake asset: its
 * managed media URL is cookie-gated CloudFront. So the worker resolves the asset
 * (which presigns the underlying object with this role's own credentials) and
 * reads the bytes, and each provider adapter hands them over in the form it
 * accepts — a `data:` URI for fal, an upload for Higgsfield.
 *
 * Web formats are preferred: the source original may be TIFF/RAW, which no
 * generation provider accepts.
 */
export async function readInputImage(
    image: InputImageRef,
    tenantId: string,
): Promise<{ bytes: Uint8Array; contentType: string }> {
    let url: string;
    if (image.kind === 'asset' && image.assetId) {
        url = await resolveAssetUrl({
            assetId: image.assetId,
            mediaType: 'image',
            accepts: image.accepts ?? ['proxy/viewing', 'still/thumbnail', 'source/original'],
            tenantId,
        });
    } else if (image.kind === 'url' && image.url) {
        // A caller-supplied URL is untrusted: read through the shared safe fetch
        // (public addresses only, pinned connection, bounded size and time).
        try {
            const downloaded = await safeDownload(image.url, {
                maxBytes: UNTRUSTED_IMAGE_MAX_BYTES,
                allowedContentTypes: UNTRUSTED_IMAGE_CONTENT_TYPES,
                timeoutMs: UNTRUSTED_MEDIA_TIMEOUT_MS,
            });
            return {
                bytes: new Uint8Array(downloaded.bytes),
                contentType: downloaded.contentType ?? 'application/octet-stream',
            };
        } catch (error) {
            if (error instanceof SafeFetchError) {
                throw new Error(
                    error.code === 'HTTP_STATUS'
                        ? `Could not read the input image: HTTP ${error.upstreamStatus}`
                        : `Could not read the input image: ${error.message}`,
                );
            }
            throw error;
        }
    } else {
        throw new Error("input.image must be kind 'asset' (with assetId) or 'url' (with url)");
    }
    // A presigned URL this service minted for its own asset: first-party, plain fetch.
    const response = await fetch(url);
    if (!response.ok) {
        throw new Error(
            `Could not read the input image${image.assetId ? ` for asset ${image.assetId}` : ''}: HTTP ${response.status}`,
        );
    }
    return {
        bytes: new Uint8Array(await response.arrayBuffer()),
        contentType: response.headers.get('content-type') ?? 'application/octet-stream',
    };
}

/** The most a staged source video may hold (the `seedvr-serving` container's own input limit). */
export const INPUT_VIDEO_MAX_BYTES = 200 * 1024 * 1024;
const INPUT_VIDEO_CONTENT_TYPES: readonly string[] = [
    'video/*',
    'application/octet-stream',
    'binary/octet-stream',
];

/**
 * Read the bytes of a request's source video, like {@link readInputImage} for an image: an
 * asset is resolved at dequeue (its proxy first, then the original), a caller's URL goes
 * through the shared safe fetch. Both are bounded to {@link INPUT_VIDEO_MAX_BYTES}.
 */
export async function readInputVideo(
    video: InputImageRef,
    tenantId: string,
): Promise<{ bytes: Uint8Array; contentType: string }> {
    if (video.kind === 'url' && video.url) {
        try {
            const downloaded = await safeDownload(video.url, {
                maxBytes: INPUT_VIDEO_MAX_BYTES,
                allowedContentTypes: INPUT_VIDEO_CONTENT_TYPES,
                timeoutMs: 5 * UNTRUSTED_MEDIA_TIMEOUT_MS,
            });
            return {
                bytes: new Uint8Array(downloaded.bytes),
                contentType: downloaded.contentType ?? 'video/mp4',
            };
        } catch (error) {
            if (error instanceof SafeFetchError) {
                throw new Error(
                    error.code === 'HTTP_STATUS'
                        ? `Could not read the input video: HTTP ${error.upstreamStatus}`
                        : `Could not read the input video: ${error.message}`,
                );
            }
            throw error;
        }
    }
    if (!(video.kind === 'asset' && video.assetId)) {
        throw new Error("input.video must be kind 'asset' (with assetId) or 'url' (with url)");
    }
    const url = await resolveAssetUrl({
        assetId: video.assetId,
        mediaType: 'video',
        accepts: video.accepts ?? ['proxy/viewing', 'source/original'],
        tenantId,
    });
    // A presigned URL this service minted for its own asset: first-party, plain fetch.
    const response = await fetch(url);
    if (!response.ok) {
        throw new Error(
            `Could not read the input video for asset ${video.assetId}: HTTP ${response.status}`,
        );
    }
    const declared = Number(response.headers.get('content-length') ?? 0);
    if (declared > INPUT_VIDEO_MAX_BYTES) {
        throw new Error(
            `The input video for asset ${video.assetId} is ${declared} bytes, above the ${INPUT_VIDEO_MAX_BYTES} limit`,
        );
    }
    const bytes = new Uint8Array(await response.arrayBuffer());
    if (bytes.length > INPUT_VIDEO_MAX_BYTES) {
        throw new Error(
            `The input video for asset ${video.assetId} is above the ${INPUT_VIDEO_MAX_BYTES} byte limit`,
        );
    }
    return { bytes, contentType: response.headers.get('content-type') ?? 'video/mp4' };
}
