/**
 * ID generation and validation utilities for Media Lake Node.js Lambda functions.
 *
 * Mirrors the Python shared_utilities.id_utils module — same newId(),
 * newPrefixedId(), newSortableId() patterns.
 *
 * Usage:
 *   import { newId, newPrefixedId, newSortableId } from '@medialake/utilities';
 *
 *   const assetId = newId();                    // UUID v4
 *   const prefixed = newPrefixedId('ast');      // "ast_a1b2c3d4e5f6g7h8"
 *   const sortable = newSortableId();           // time-sortable ID
 */

/**
 * Generate a new unique ID (UUID v4).
 * Single swap point to migrate to ULID or another format later.
 */
export function newId(): string {
    return crypto.randomUUID();
}

/**
 * Generate a short hex ID for S3 paths, upload slugs, etc.
 */
export function newShortId(length = 8): string {
    return crypto.randomUUID().replace(/-/g, '').slice(0, length);
}

/**
 * Generate a prefixed ID for self-describing identifiers.
 *
 * Makes IDs immediately recognizable in logs and DynamoDB:
 * "ast_a1b2c3d4e5f6g7h8", "col_e5f6g7h8i9j0k1l2"
 */
export function newPrefixedId(prefix: string): string {
    return `${prefix}_${crypto.randomUUID().replace(/-/g, '').slice(0, 16)}`;
}

/**
 * Generate a time-sortable unique ID.
 *
 * Combines millisecond timestamp with random suffix for IDs that
 * sort chronologically. Format: {timestamp_hex}_{random_hex}
 */
export function newSortableId(): string {
    const tsHex = Date.now().toString(16).padStart(12, '0');
    const randHex = crypto.randomUUID().replace(/-/g, '').slice(0, 12);
    return `${tsHex}_${randHex}`;
}

/**
 * Validate a UUID string format.
 *
 * @throws {Error} If the value is not a valid UUID.
 */
export function validateUuid(value: string, fieldName = 'id'): string {
    const uuidRegex =
        /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    if (!uuidRegex.test(value)) {
        throw new Error(`Invalid ${fieldName} format. Expected UUID.`);
    }
    return value;
}

/**
 * Check if a string is a valid UUID without throwing.
 */
export function isValidUuid(value: string): boolean {
    const uuidRegex =
        /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    return uuidRegex.test(value);
}
