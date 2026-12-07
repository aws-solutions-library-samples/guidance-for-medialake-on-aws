/**
 * Response helpers for Media Lake Node.js Lambda functions.
 *
 * Mirrors the Python shared_utilities.api_helpers response functions —
 * same envelope format, same field names, same behavior.
 *
 * Envelope invariant: `data` is always a JSON object, never an array.
 * - Single resource: `{ "data": {...}, "meta": {...} }`
 * - Non-paginated list: `{ "data": { "items": [...] }, "meta": {...} }`
 * - Paginated list: `{ "data": { "items": [...], "pagination": {...} }, "meta": {...} }`
 * - Error: `{ "error": {...}, "meta": {...} }` (no `data` key)
 *
 * Usage:
 *   import { jsonResponse, paginatedResponse, noContentResponse } from '@medialake/utilities';
 *
 *   return jsonResponse({ id: '123', name: 'test' });
 *   return paginatedResponse(items, { nextCursor: cursor, pageSize: 20 });
 *   return noContentResponse();
 */

import type { APIGatewayProxyResult } from 'aws-lambda';

export interface ResponseMeta {
    timestamp: string;
    requestId?: string;
    correlationId?: string;
    [key: string]: unknown;
}

export interface PaginationInfo {
    nextCursor: string | null;
    hasMore: boolean;
    pageSize?: number;
}

export interface PaginatedResponseOptions {    nextCursor?: string | null;
    hasMore?: boolean;
    pageSize?: number;
    total?: number;
    /**
     * Extra `meta` entries, merged with the standard timestamp.
     *
     * For facts ABOUT the answer rather than part of it — the tiered invocation read
     * reports which storage tier served the page and whether an archive query could
     * hold more. That does not belong in `data.items` (it is not an item) or in
     * `pagination` (it is not about paging), and a caller forced to infer it from an
     * empty list is a caller that will infer wrong.
     */
    meta?: Record<string, unknown>;
}

function buildMeta(extra?: Record<string, unknown>): ResponseMeta {
    const meta: ResponseMeta = {
        timestamp: new Date().toISOString().replace('+00:00', 'Z'),
    };
    if (extra) {
        Object.assign(meta, extra);
    }
    return meta;
}

/**
 * Create a JSON response with the standard Media Lake envelope.
 *
 * If `data` is an array, it is auto-wrapped as `{ items: [...] }` so that
 * `data` is always a JSON object, never an array.
 *
 * Envelope format:
 * ```json
 * { "data": {...}, "meta": { "timestamp": "..." } }
 * ```
 */
export function jsonResponse(
    data: unknown,
    statusCode = 200,
    options?: { includeMeta?: boolean; meta?: Record<string, unknown> },
): APIGatewayProxyResult {
    const includeMeta = options?.includeMeta ?? true;

    // Enforce data-is-always-object invariant: wrap arrays in { items: [...] }
    const responseData = Array.isArray(data) ? { items: data } : data;

    const body: Record<string, unknown> = {
        data: responseData,
    };

    if (includeMeta) {
        body.meta = buildMeta(options?.meta);
    }

    return {
        statusCode,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    };
}

/**
 * Create a paginated JSON response matching the frontend ApiListResponse.
 *
 * Items and pagination are nested inside `data` so that `data` is always
 * a JSON object.
 *
 * Envelope format:
 * ```json
 * {
 *   "data": {
 *     "items": [...],
 *     "pagination": { "nextCursor": "...", "hasMore": true, "pageSize": 20 }
 *   },
 *   "meta": { "timestamp": "..." }
 * }
 * ```
 */
export function paginatedResponse(
    items: unknown[],
    options?: PaginatedResponseOptions,
): APIGatewayProxyResult {
    const nextCursor = options?.nextCursor ?? null;
    const hasMore = options?.hasMore ?? nextCursor !== null;

    const pagination: PaginationInfo = {
        nextCursor,
        hasMore,
    };
    if (options?.pageSize !== undefined) {
        pagination.pageSize = options.pageSize;
    }

    const body: Record<string, unknown> = {
        data: {
            items,
            pagination,
        },
        meta: buildMeta(options?.meta),
    };

    return {
        statusCode: 200,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    };
}

/**
 * Create a standardized error response.
 *
 * Error responses contain `error` and `meta` — no `data` key.
 */
export function errorResponse(
    statusCode: number,
    code: string,
    message: string,
    field?: string,
    details?: Array<{ field: string; message: string }>,
): APIGatewayProxyResult {
    const error: Record<string, unknown> = { code, message };

    if (field) {
        error.details = [{ field, message }];
    } else if (details) {
        error.details = details;
    }

    const body = {
        error,
        meta: buildMeta(),
    };

    return {
        statusCode,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    };
}

/**
 * Create a 204 No Content response.
 */
export function noContentResponse(): APIGatewayProxyResult {
    return {
        statusCode: 204,
        headers: { 'Content-Type': 'application/json' },
        body: '',
    };
}
