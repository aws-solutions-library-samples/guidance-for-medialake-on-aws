/**
 * Reference library routes.
 *
 *   GET  /models/libraries/{collectionId}          every provider's prepared resource status
 *   POST /models/libraries/{collectionId}/prepare  { providerId } → 202, the row as `preparing`
 *   POST /models/libraries/{collectionId}/attach   { providerId, resourceId } → hand-attach
 *
 * The caller's identity travels on the signed Collections read, so a person who
 * cannot edit the collection is refused by Collections; the route's own
 * permission (`models:invoke`) is the "may invoke the provider" half. The library
 * page reads only the status: the provider id is a Models concern.
 */

import { z } from 'zod';
import { errorResponse, jsonResponse } from '@medialake/utilities';
import type { RouteHandler } from '../router.js';
import { onBehalfOfFrom } from './invoke.js';
import {
    attachResource,
    requestPrepare,
} from '../../application/library-resources.js';
import { listPreparedResources, type PreparedResource } from '../../infra/prepared-resource-repository.js';

const PrepareSchema = z.object({ providerId: z.string().min(1).max(64) }).strict();
const AttachSchema = z
    .object({ providerId: z.string().min(1).max(64), resourceId: z.string().min(1).max(256) })
    .strict();

export function renderPreparedResource(row: PreparedResource): Record<string, unknown> {
    return {
        collectionId: row.collectionId,
        providerId: row.providerId,
        kind: row.kind,
        status: row.status,
        resourceId: row.resourceId ?? null,
        attached: row.attached,
        assetsDigest: row.assetsDigest ?? null,
        error: row.error ?? null,
        requestedBy: row.requestedBy ?? null,
        createdAt: row.createdAt,
        updatedAt: row.updatedAt,
    };
}

export const getLibrary: RouteHandler = async (_event, ctx, params) => {
    const rows = await listPreparedResources(ctx.tenantId, params.collectionId);
    return jsonResponse({ collectionId: params.collectionId, resources: rows.map(renderPreparedResource) });
};

export const prepareLibrary: RouteHandler = async (event, ctx, params) => {
    const parsed = PrepareSchema.safeParse(event.body ? JSON.parse(event.body) : {});
    if (!parsed.success) {
        return errorResponse(
            422,
            'VALIDATION_ERROR',
            'Invalid request body',
            undefined,
            parsed.error.issues.map((i) => ({ field: i.path.join('.'), message: i.message })),
        );
    }
    const row = await requestPrepare({
        collectionId: params.collectionId,
        providerId: parsed.data.providerId,
        ctx: { tenantId: ctx.tenantId, onBehalfOf: onBehalfOfFrom(ctx) },
        requestedBy: ctx.userId,
    });
    return jsonResponse(renderPreparedResource(row), 202);
};

export const attachLibrary: RouteHandler = async (event, ctx, params) => {
    const parsed = AttachSchema.safeParse(event.body ? JSON.parse(event.body) : {});
    if (!parsed.success) {
        return errorResponse(
            422,
            'VALIDATION_ERROR',
            'Invalid request body',
            undefined,
            parsed.error.issues.map((i) => ({ field: i.path.join('.'), message: i.message })),
        );
    }
    const row = await attachResource({
        collectionId: params.collectionId,
        providerId: parsed.data.providerId,
        resourceId: parsed.data.resourceId,
        ctx: { tenantId: ctx.tenantId, onBehalfOf: onBehalfOfFrom(ctx) },
        requestedBy: ctx.userId,
    });
    return jsonResponse(renderPreparedResource(row));
};
