/**
 * Pagination utilities for Media Lake Node.js Lambda functions.
 *
 * Mirrors the Python shared_utilities.pagination module — same opaque
 * cursor encoding/decoding, same validation helpers.
 *
 * Usage:
 *   import { encodeCursor, decodeCursor, validatePaginationParams } from '@medialake/utilities';
 *
 *   const cursor = encodeCursor(lastEvaluatedKey);
 *   const lastKey = decodeCursor(requestCursor);
 */

/**
 * Encode a DynamoDB LastEvaluatedKey as an opaque cursor token.
 * Uses URL-safe base64 encoding.
 */
export function encodeCursor(
    lastEvaluatedKey: Record<string, unknown> | null | undefined,
): string | null {
    if (!lastEvaluatedKey) return null;
    const payload = JSON.stringify(lastEvaluatedKey);
    return Buffer.from(payload, 'utf-8').toString('base64url');
}

/**
 * Decode an opaque cursor token back to a DynamoDB ExclusiveStartKey.
 *
 * @throws {Error} If the token is invalid or corrupted.
 */
export function decodeCursor(token: string): Record<string, unknown> {
    try {
        const payload = Buffer.from(token, 'base64url').toString('utf-8');
        return JSON.parse(payload) as Record<string, unknown>;
    } catch (e) {
        throw new Error(`Invalid pagination cursor: ${e}`);
    }
}

/**
 * Validate and normalize pagination parameters.
 *
 * @returns Tuple of [validatedLimit, validatedCursor].
 */
export function validatePaginationParams(options?: {
    limit?: number | null;
    cursor?: string | null;
    maxLimit?: number;
    defaultLimit?: number;
}): [number, string | null] {
    const maxLimit = options?.maxLimit ?? 100;
    const defaultLimit = options?.defaultLimit ?? 20;

    const validatedLimit = Math.min(
        Math.max(options?.limit ?? defaultLimit, 1),
        maxLimit,
    );

    let validatedCursor: string | null = null;
    if (options?.cursor) {
        const trimmed = options.cursor.trim();
        if (trimmed) validatedCursor = trimmed;
    }

    return [validatedLimit, validatedCursor];
}

/**
 * Calculate offset for offset-based pagination (e.g., OpenSearch).
 */
export function calculateOffset(page: number, pageSize: number): number {
    return Math.max(0, page - 1) * pageSize;
}
