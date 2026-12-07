/**
 * Tests for job de-duplication keys.
 *
 * A queued invocation can hold a model for fifteen minutes and bill for all of
 * it, so a duplicate submission is a duplicate charge. Pipelines retry as a matter
 * of course — Step Functions retries a node, and the node middleware's HTTP client
 * retries a timed-out request — so these paths are load-bearing.
 *
 */

import { describe, it, expect } from 'vitest';
import {
    deriveIdempotencyKey,
    jobIdForKey,
    readIdempotencyKey,
} from '../../application/idempotency.js';

describe('readIdempotencyKey', () => {
    it('reads the header regardless of casing', () => {
        // API Gateway does not guarantee header casing.
        expect(readIdempotencyKey({ 'Idempotency-Key': 'k-1' })).toBe('k-1');
        expect(readIdempotencyKey({ 'idempotency-key': 'k-1' })).toBe('k-1');
        expect(readIdempotencyKey({ 'IDEMPOTENCY-KEY': 'k-1' })).toBe('k-1');
    });

    it('returns null when absent or empty', () => {
        expect(readIdempotencyKey({})).toBeNull();
        expect(readIdempotencyKey(undefined)).toBeNull();
        expect(readIdempotencyKey({ 'Idempotency-Key': '' })).toBeNull();
        expect(readIdempotencyKey({ 'Idempotency-Key': '   ' })).toBeNull();
    });

    it('caps an implausibly long key', () => {
        expect(readIdempotencyKey({ 'Idempotency-Key': 'a'.repeat(1000) })).toHaveLength(256);
    });
});

describe('deriveIdempotencyKey', () => {
    const base = { tenantId: 't-1', invocationType: 'chat', now: 1_700_000_000_000 };

    it('is stable for the same request in the same window', () => {
        const a = deriveIdempotencyKey({ ...base, body: { model: 'm', input: { x: 1 } } });
        const b = deriveIdempotencyKey({ ...base, body: { model: 'm', input: { x: 1 } } });
        expect(a).toBe(b);
    });

    it('ignores key order, so an equivalent body dedupes', () => {
        // JSON.stringify preserves insertion order, so without canonicalization two
        // structurally identical bodies built differently would hash differently
        // and the mechanism would silently never match.
        const a = deriveIdempotencyKey({ ...base, body: { model: 'm', mode: 'chat' } });
        const b = deriveIdempotencyKey({ ...base, body: { mode: 'chat', model: 'm' } });
        expect(a).toBe(b);
    });

    it('canonicalizes nested objects too', () => {
        const a = deriveIdempotencyKey({
            ...base,
            body: { input: { temperature: 1, maxTokens: 2 } },
        });
        const b = deriveIdempotencyKey({
            ...base,
            body: { input: { maxTokens: 2, temperature: 1 } },
        });
        expect(a).toBe(b);
    });

    it('preserves array order, which is meaningful', () => {
        // Messages are ordered; two different conversations must not collide.
        const a = deriveIdempotencyKey({ ...base, body: { messages: ['a', 'b'] } });
        const b = deriveIdempotencyKey({ ...base, body: { messages: ['b', 'a'] } });
        expect(a).not.toBe(b);
    });

    it('separates different requests, tenants and invocation types', () => {
        const body = { model: 'm' };
        const mine = deriveIdempotencyKey({ ...base, body });
        expect(deriveIdempotencyKey({ ...base, body: { model: 'other' } })).not.toBe(mine);
        expect(deriveIdempotencyKey({ ...base, tenantId: 't-2', body })).not.toBe(mine);
        expect(deriveIdempotencyKey({ ...base, invocationType: 'batch', body })).not.toBe(mine);
    });

    it('separates windows, so an intentional resubmission later is a new job', () => {
        const body = { model: 'm' };
        const now = deriveIdempotencyKey({ ...base, body });
        const later = deriveIdempotencyKey({ ...base, body, now: base.now + 6 * 60 * 1000 });
        expect(later).not.toBe(now);
    });
});

describe('jobIdForKey', () => {
    it('maps a key to one job id', () => {
        expect(jobIdForKey('t-1', 'k-1')).toBe(jobIdForKey('t-1', 'k-1'));
    });

    it('scopes by tenant, so one tenant cannot collide with another', () => {
        expect(jobIdForKey('t-1', 'k-1')).not.toBe(jobIdForKey('t-2', 'k-1'));
    });

    it('produces a URL-safe fixed-length id', () => {
        // It goes straight into statusUrl.
        const id = jobIdForKey('t-1', 'exec-1:node-1:0');
        expect(id).toHaveLength(32);
        expect(id).toMatch(/^[0-9a-f]+$/);
    });
});
