import { describe, it, expect } from 'vitest';
import {
    jsonResponse,
    paginatedResponse,
    noContentResponse,
    errorResponse,
} from '../src/responses.js';

describe('jsonResponse', () => {
    it('returns 200 with standard envelope', () => {
        const result = jsonResponse({ id: '123', name: 'test' });

        expect(result.statusCode).toBe(200);
        expect(result.headers).toEqual({ 'Content-Type': 'application/json' });

        const body = JSON.parse(result.body);
        expect(body.data).toEqual({ id: '123', name: 'test' });
        expect(body.meta).toBeDefined();
        expect(body.meta.timestamp).toBeDefined();
        expect(body.success).toBeUndefined();
    });

    it('auto-wraps array data inside items', () => {
        const result = jsonResponse([1, 2, 3]);
        const body = JSON.parse(result.body);

        expect(body.data).toEqual({ items: [1, 2, 3] });
        expect(Array.isArray(body.data)).toBe(false);
    });

    it('auto-wraps empty array', () => {
        const result = jsonResponse([]);
        const body = JSON.parse(result.body);

        expect(body.data).toEqual({ items: [] });
    });

    it('supports custom status code', () => {
        const result = jsonResponse({ id: 'new' }, 201);
        expect(result.statusCode).toBe(201);
    });

    it('excludes meta when includeMeta is false', () => {
        const result = jsonResponse({ id: '1' }, 200, { includeMeta: false });
        const body = JSON.parse(result.body);

        expect(body.data).toEqual({ id: '1' });
        expect(body.meta).toBeUndefined();
    });

    it('merges extra meta fields', () => {
        const result = jsonResponse({ id: '1' }, 200, {
            meta: { requestId: 'req-abc' },
        });
        const body = JSON.parse(result.body);

        expect(body.meta.requestId).toBe('req-abc');
        expect(body.meta.timestamp).toBeDefined();
    });
});

describe('paginatedResponse', () => {
    it('returns paginated envelope with items and pagination nested in data', () => {
        const items = [{ id: '1' }, { id: '2' }];
        const result = paginatedResponse(items, {
            nextCursor: 'abc123',
            pageSize: 20,
        });

        expect(result.statusCode).toBe(200);
        const body = JSON.parse(result.body);

        expect(body.data.items).toEqual(items);
        expect(body.data.pagination.nextCursor).toBe('abc123');
        expect(body.data.pagination.hasMore).toBe(true);
        expect(body.data.pagination.pageSize).toBe(20);
        expect(body.meta.timestamp).toBeDefined();
        expect(body.success).toBeUndefined();
        // No top-level pagination key
        expect(body.pagination).toBeUndefined();
    });

    it('sets hasMore to false when no cursor', () => {
        const result = paginatedResponse([]);
        const body = JSON.parse(result.body);

        expect(body.data.pagination.nextCursor).toBeNull();
        expect(body.data.pagination.hasMore).toBe(false);
    });

    it('allows explicit hasMore override', () => {
        const result = paginatedResponse([], { hasMore: true });
        const body = JSON.parse(result.body);

        expect(body.data.pagination.hasMore).toBe(true);
    });

    it('merges extra meta alongside the standard timestamp', () => {
        // For facts ABOUT the answer rather than part of it: the tiered invocation
        // read reports which storage tier served the page, which belongs neither in
        // data.items (it is not an item) nor in pagination (it is not about paging).
        const result = paginatedResponse([], {
            meta: { searchedTier: 'recent', window: '30d', coldQueryAvailable: true },
        });
        const body = JSON.parse(result.body);

        expect(body.meta.searchedTier).toBe('recent');
        expect(body.meta.window).toBe('30d');
        expect(body.meta.coldQueryAvailable).toBe(true);
        // The standard field survives the merge.
        expect(body.meta.timestamp).toBeDefined();
    });

    it('omits extra meta when none is supplied', () => {
        const result = paginatedResponse([]);
        const body = JSON.parse(result.body);

        expect(Object.keys(body.meta)).toEqual(['timestamp']);
    });
});

describe('noContentResponse', () => {
    it('returns 204 with empty body', () => {
        const result = noContentResponse();

        expect(result.statusCode).toBe(204);
        expect(result.body).toBe('');
        expect(result.headers).toEqual({ 'Content-Type': 'application/json' });
    });
});

describe('errorResponse', () => {
    it('returns error envelope with code and message, no success or data keys', () => {
        const result = errorResponse(400, 'VALIDATION_ERROR', 'Name is required');

        expect(result.statusCode).toBe(400);
        const body = JSON.parse(result.body);

        expect(body.error.code).toBe('VALIDATION_ERROR');
        expect(body.error.message).toBe('Name is required');
        expect(body.meta.timestamp).toBeDefined();
        expect(body.success).toBeUndefined();
        expect(body.data).toBeUndefined();
    });

    it('includes field-level detail when field is provided', () => {
        const result = errorResponse(400, 'VALIDATION_ERROR', 'Required', 'name');
        const body = JSON.parse(result.body);

        expect(body.error.details).toEqual([{ field: 'name', message: 'Required' }]);
    });

    it('includes multiple details when details array is provided', () => {
        const details = [
            { field: 'name', message: 'Required' },
            { field: 'email', message: 'Invalid format' },
        ];
        const result = errorResponse(400, 'VALIDATION_ERROR', 'Invalid', undefined, details);
        const body = JSON.parse(result.body);

        expect(body.error.details).toEqual(details);
    });
});
