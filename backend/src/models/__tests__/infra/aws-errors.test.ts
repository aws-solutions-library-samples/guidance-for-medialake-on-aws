/**
 * Which errors mean "the provider refused for rate, nothing ran" — the only errors a
 * synchronous call may be repeated on without paying twice.
 */
import { describe, expect, it } from 'vitest';
import { isProviderThrottle, providerThrottle } from '../../infra/aws-errors.js';

const named = (name: string, extra: Record<string, unknown> = {}) =>
    Object.assign(new Error(name), { name, ...extra });

describe('isProviderThrottle', () => {
    it('matches provider rate refusals', () => {
        expect(isProviderThrottle(named('ThrottlingException'))).toBe(true);
        expect(isProviderThrottle(named('ServiceQuotaExceededException'))).toBe(true);
        expect(isProviderThrottle(named('AI_APICallError', { statusCode: 429 }))).toBe(true);
        expect(
            isProviderThrottle(named('ElevenLabsError', { statusCode: 429, retryable: true })),
        ).toBe(true);
        expect(isProviderThrottle(named('MediaGenerationError', { throttled: true }))).toBe(true);
    });

    it('unwraps an AI SDK RetryError to the provider error it gave up on', () => {
        const retry = named('AI_RetryError', {
            lastError: named('AI_APICallError', { statusCode: 429 }),
        });
        expect(isProviderThrottle(retry)).toBe(true);
    });

    it('does NOT match a storage throttle — re-running would pay for the generation again', () => {
        const slowDown = named('SlowDown', {
            $retryable: { throttling: true },
            $metadata: { httpStatusCode: 503 },
        });
        expect(isProviderThrottle(slowDown)).toBe(false);
    });

    it('does not match other failures', () => {
        expect(isProviderThrottle(named('AI_APICallError', { statusCode: 500 }))).toBe(false);
        expect(isProviderThrottle(named('ValidationException'))).toBe(false);
        expect(isProviderThrottle('nope')).toBe(false);
    });

    it('providerThrottle carries a positive Retry-After', () => {
        expect(providerThrottle(named('X', { throttled: true, retryAfterSeconds: 12 }))).toEqual({
            retryAfterSeconds: 12,
        });
        expect(providerThrottle(named('X', { throttled: true }))).toEqual({});
        expect(providerThrottle(named('ValidationException'))).toBeNull();
    });
});
