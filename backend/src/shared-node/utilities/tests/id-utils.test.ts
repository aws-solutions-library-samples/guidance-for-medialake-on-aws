import { describe, it, expect, vi } from 'vitest';
import {
    newId,
    newPrefixedId,
    newSortableId,
    validateUuid,
    isValidUuid,
} from '../src/id-utils.js';

describe('newId', () => {
    it('returns a valid UUID v4', () => {
        const id = newId();
        expect(isValidUuid(id)).toBe(true);
    });

    it('returns unique values', () => {
        const ids = new Set(Array.from({ length: 50 }, () => newId()));
        expect(ids.size).toBe(50);
    });
});

describe('newPrefixedId', () => {
    it('returns id with given prefix', () => {
        const id = newPrefixedId('ast');

        expect(id).toMatch(/^ast_[0-9a-f]{16}$/);
    });

    it('returns unique values', () => {
        const ids = new Set(Array.from({ length: 50 }, () => newPrefixedId('col')));
        expect(ids.size).toBe(50);
    });
});

describe('newSortableId', () => {
    it('returns a time-sortable id with hex timestamp and random suffix', () => {
        const id = newSortableId();

        expect(id).toMatch(/^[0-9a-f]{12}_[0-9a-f]{12}$/);
    });

    it('sorts chronologically', () => {
        // newSortableId is sortable at millisecond granularity: the random
        // suffix means two IDs minted in the SAME millisecond have no defined
        // order. Drive the clock forward so the timestamps differ — that's the
        // property consumers rely on (a later id sorts after an earlier one).
        vi.useFakeTimers();
        try {
            vi.setSystemTime(new Date('2026-01-01T00:00:00.000Z'));
            const first = newSortableId();
            vi.setSystemTime(new Date('2026-01-01T00:00:00.001Z'));
            const second = newSortableId();

            expect(first < second).toBe(true);
        } finally {
            vi.useRealTimers();
        }
    });
});

describe('validateUuid', () => {
    it('returns the UUID when valid', () => {
        const uuid = newId();
        expect(validateUuid(uuid)).toBe(uuid);
    });

    it('throws on invalid UUID', () => {
        expect(() => validateUuid('not-a-uuid')).toThrow(/Invalid.*format.*UUID/);
    });

    it('includes field name in error message', () => {
        expect(() => validateUuid('bad', 'assetId')).toThrow(/assetId/);
    });
});

describe('isValidUuid', () => {
    it('returns true for valid UUID', () => {
        expect(isValidUuid('a1b2c3d4-e5f6-7890-abcd-ef1234567890')).toBe(true);
    });

    it('returns false for invalid string', () => {
        expect(isValidUuid('not-a-uuid')).toBe(false);
    });

    it('returns false for empty string', () => {
        expect(isValidUuid('')).toBe(false);
    });

    it('is case-insensitive', () => {
        expect(isValidUuid('A1B2C3D4-E5F6-7890-ABCD-EF1234567890')).toBe(true);
    });
});
