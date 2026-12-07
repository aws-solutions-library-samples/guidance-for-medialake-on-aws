import { describe, it, expect } from 'vitest';
import {
    encodeCursor,
    decodeCursor,
    validatePaginationParams,
} from '../src/pagination.js';

describe('encodeCursor', () => {
    it('encodes a DynamoDB key as base64url string', () => {
        const key = { PK: 'TENANT#t-1', SK: 'ITEM#i-1' };
        const cursor = encodeCursor(key);

        expect(cursor).toBeTypeOf('string');
        expect(cursor!.length).toBeGreaterThan(0);
    });

    it('returns null for null input', () => {
        expect(encodeCursor(null)).toBeNull();
    });

    it('returns null for undefined input', () => {
        expect(encodeCursor(undefined)).toBeNull();
    });
});

describe('decodeCursor', () => {
    it('round-trips with encodeCursor', () => {
        const key = { PK: 'TENANT#t-1', SK: 'ITEM#i-1' };
        const cursor = encodeCursor(key)!;
        const decoded = decodeCursor(cursor);

        expect(decoded).toEqual(key);
    });

    it('throws on invalid cursor', () => {
        expect(() => decodeCursor('not-valid-base64!!!')).toThrow(
            /Invalid pagination cursor/,
        );
    });
});

describe('validatePaginationParams', () => {
    it('returns defaults when no options provided', () => {
        const [limit, cursor] = validatePaginationParams();

        expect(limit).toBe(20);
        expect(cursor).toBeNull();
    });

    it('clamps limit to maxLimit', () => {
        const [limit] = validatePaginationParams({ limit: 500 });
        expect(limit).toBe(100);
    });

    it('clamps limit to minimum of 1', () => {
        const [limit] = validatePaginationParams({ limit: -5 });
        expect(limit).toBe(1);
    });

    it('uses custom defaultLimit', () => {
        const [limit] = validatePaginationParams({ defaultLimit: 50 });
        expect(limit).toBe(50);
    });

    it('uses custom maxLimit', () => {
        const [limit] = validatePaginationParams({ limit: 200, maxLimit: 150 });
        expect(limit).toBe(150);
    });

    it('trims and returns cursor', () => {
        const [, cursor] = validatePaginationParams({ cursor: '  abc  ' });
        expect(cursor).toBe('abc');
    });

    it('returns null for empty cursor', () => {
        const [, cursor] = validatePaginationParams({ cursor: '   ' });
        expect(cursor).toBeNull();
    });

    it('returns null for null cursor', () => {
        const [, cursor] = validatePaginationParams({ cursor: null });
        expect(cursor).toBeNull();
    });
});
