/**
 * Collections Service gateway — a reference library's identity and items.
 *
 * Signed `GET /collections/{id}` and `GET /collections/{id}/items?ordered=true` as the
 * `models-api` principal (ceiling: `collections:read`, `collections.items:list`),
 * forwarding the invocation's tenant and, when a person made the call, their identity
 * (`X-On-Behalf-Of-User`) so a playground or chat Run is authorized on THEIR read of
 * the collection. A pipeline run carries no person: tenant and existence only.
 */

import { HttpRequest } from '@smithy/protocol-http';
import { signPlatformRequest } from './platform-signing.js';
import { serviceUrl } from './service-urls.js';
import type { RequestContext } from '../domain/models.js';

const TIMEOUT_MS = 5000;

export class CollectionNotFoundError extends Error {
    public readonly code = 'LIBRARY_COLLECTION_NOT_FOUND';
    public readonly statusCode = 404;
    constructor(collectionId: string) {
        super(`Reference library collection '${collectionId}' was not found or has been deleted`);
        this.name = 'CollectionNotFoundError';
    }
}

export class CollectionForbiddenError extends Error {
    public readonly code = 'LIBRARY_COLLECTION_FORBIDDEN';
    public readonly statusCode = 403;
    constructor(collectionId: string) {
        super(`You do not have access to reference library collection '${collectionId}'`);
        this.name = 'CollectionForbiddenError';
    }
}

export interface LibraryCollection {
    collectionId: string;
    name: string;
    collectionTypeId: string;
    /** Soft-deleted collections are reported, so a run can name the problem. */
    deleted: boolean;
}

export interface LibraryItem {
    assetId: string;
}

type Ctx = Pick<RequestContext, 'tenantId' | 'onBehalfOf'>;

async function signedGet(path: string, ctx: Ctx): Promise<Response> {
    const region = process.env.AWS_REGION || 'us-east-1';
    const url = new URL(serviceUrl('/collections', path));
    const request = new HttpRequest({
        method: 'GET',
        protocol: url.protocol,
        hostname: url.hostname,
        port: url.port ? Number(url.port) : undefined,
        path: url.pathname,
        query: Object.fromEntries(url.searchParams),
        headers: {
            host: url.hostname,
            'X-Source-Service': 'models-api',
            'X-Tenant-ID': ctx.tenantId,
            ...(ctx.onBehalfOf?.userId
                ? {
                      'X-On-Behalf-Of-User': ctx.onBehalfOf.userId,
                      ...(ctx.onBehalfOf.permissions.length
                          ? { 'X-On-Behalf-Of-Permissions': ctx.onBehalfOf.permissions.join(',') }
                          : {}),
                  }
                : {}),
        },
    });
    const signed = await signPlatformRequest(request, region);
    return fetch(url.toString(), {
        method: 'GET',
        headers: signed.headers as Record<string, string>,
        signal: AbortSignal.timeout(TIMEOUT_MS),
    });
}

function refuse(status: number, collectionId: string): never {
    if (status === 404) throw new CollectionNotFoundError(collectionId);
    if (status === 403 || status === 401) throw new CollectionForbiddenError(collectionId);
    throw new Error(`Collections Service answered HTTP ${status} for '${collectionId}'`);
}

export async function getLibraryCollection(collectionId: string, ctx: Ctx): Promise<LibraryCollection> {
    const response = await signedGet(encodeURIComponent(collectionId), ctx);
    if (!response.ok) refuse(response.status, collectionId);
    const parsed = (await response.json()) as { data?: Record<string, unknown> };
    const data = parsed.data ?? {};
    return {
        collectionId: String(data.id ?? data.collectionId ?? collectionId),
        name: String(data.name ?? ''),
        collectionTypeId: String(data.typeId ?? data.type_id ?? ''),
        deleted: data.status === 'deleted' || Boolean(data.deletedAt ?? data.deleted_at),
    };
}

/** Most items one library reads: a provider takes a handful of samples, never a bulk set. */
const MAX_LIBRARY_ITEMS = 500;

/** The collection's asset ids in order key order (the Collections items listing). */
export async function listLibraryItems(collectionId: string, ctx: Ctx): Promise<LibraryItem[]> {
    const out: LibraryItem[] = [];
    let cursor: string | undefined;
    do {
        const query = cursor ? `?cursor=${encodeURIComponent(cursor)}` : '';
        const response = await signedGet(`${encodeURIComponent(collectionId)}/items${query}`, ctx);
        if (!response.ok) refuse(response.status, collectionId);
        const parsed = (await response.json()) as {
            data?: {
                items?: Record<string, unknown>[];
                pagination?: { nextCursor?: string | null };
            };
        };
        for (const item of parsed.data?.items ?? []) {
            if (item.kind !== 'asset') continue;
            const ref = (item.ref ?? {}) as { assetId?: string; asset_id?: string };
            const assetId = ref.assetId ?? ref.asset_id;
            if (assetId) out.push({ assetId: String(assetId) });
        }
        cursor = parsed.data?.pagination?.nextCursor ?? undefined;
    } while (cursor && out.length < MAX_LIBRARY_ITEMS);
    return out.slice(0, MAX_LIBRARY_ITEMS);
}
