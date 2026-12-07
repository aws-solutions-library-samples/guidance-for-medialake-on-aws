import { describe, it, expect } from 'vitest';
import {
    MediaLakeError,
    ValidationError,
    NotFoundError,
    ForbiddenError,
    TenantMismatchError,
    ConflictError,
    RateLimitedError,
    SystemResourceError,
    CircuitBreakerOpenError,
} from '../src/exceptions.js';

describe('MediaLakeError', () => {
    it('has default error code and status', () => {
        const err = new MediaLakeError('something broke');

        expect(err.message).toBe('something broke');
        expect(err.errorCode).toBe('INTERNAL_ERROR');
        expect(err.statusCode).toBe(500);
        expect(err.name).toBe('MediaLakeError');
        expect(err).toBeInstanceOf(Error);
    });

    it('accepts custom error code and status', () => {
        const err = new MediaLakeError('custom', 'CUSTOM_CODE', 418);

        expect(err.errorCode).toBe('CUSTOM_CODE');
        expect(err.statusCode).toBe(418);
    });
});

describe('ValidationError', () => {
    it('has correct code and status', () => {
        const err = new ValidationError('bad input', 'email');

        expect(err.errorCode).toBe('VALIDATION_ERROR');
        expect(err.statusCode).toBe(400);
        expect(err.field).toBe('email');
        expect(err.name).toBe('ValidationError');
        expect(err).toBeInstanceOf(MediaLakeError);
    });
});

describe('NotFoundError', () => {
    it('has correct code and status', () => {
        const err = new NotFoundError('Asset not found');

        expect(err.errorCode).toBe('NOT_FOUND');
        expect(err.statusCode).toBe(404);
        expect(err.name).toBe('NotFoundError');
        expect(err).toBeInstanceOf(MediaLakeError);
    });
});

describe('ForbiddenError', () => {
    it('has correct code and default message', () => {
        const err = new ForbiddenError();

        expect(err.errorCode).toBe('FORBIDDEN');
        expect(err.statusCode).toBe(403);
        expect(err.message).toBe('Access denied');
    });
});

describe('TenantMismatchError', () => {
    it('has correct code and default message', () => {
        const err = new TenantMismatchError();

        expect(err.errorCode).toBe('TENANT_MISMATCH');
        expect(err.statusCode).toBe(403);
        expect(err.message).toBe('Cross-tenant access denied');
    });
});

describe('ConflictError', () => {
    it('has correct code and status', () => {
        const err = new ConflictError('Duplicate name');

        expect(err.errorCode).toBe('CONFLICT');
        expect(err.statusCode).toBe(409);
    });
});

describe('RateLimitedError', () => {
    it('has correct code, status, and rate limit fields', () => {
        const err = new RateLimitedError('slow down', 30, 50, 1234567890);

        expect(err.errorCode).toBe('RATE_LIMITED');
        expect(err.statusCode).toBe(429);
        expect(err.retryAfter).toBe(30);
        expect(err.limit).toBe(50);
        expect(err.remaining).toBe(0);
        expect(err.resetTime).toBe(1234567890);
    });

    it('has sensible defaults', () => {
        const err = new RateLimitedError();

        expect(err.retryAfter).toBe(60);
        expect(err.limit).toBe(100);
    });
});

describe('SystemResourceError', () => {
    it('has correct code and status', () => {
        const err = new SystemResourceError();

        expect(err.errorCode).toBe('SYSTEM_RESOURCE');
        expect(err.statusCode).toBe(403);
    });
});

describe('CircuitBreakerOpenError', () => {
    it('has correct code, status, and service name', () => {
        const err = new CircuitBreakerOpenError('opensearch');

        expect(err.errorCode).toBe('SERVICE_UNAVAILABLE');
        expect(err.statusCode).toBe(503);
        expect(err.serviceName).toBe('opensearch');
        expect(err.message).toContain('opensearch');
    });
});

describe('exception hierarchy', () => {
    it('all errors extend MediaLakeError', () => {
        const errors = [
            new ValidationError('x'),
            new NotFoundError('x'),
            new ForbiddenError(),
            new TenantMismatchError(),
            new ConflictError('x'),
            new RateLimitedError(),
            new SystemResourceError(),
            new CircuitBreakerOpenError('svc'),
        ];

        for (const err of errors) {
            expect(err).toBeInstanceOf(MediaLakeError);
            expect(err).toBeInstanceOf(Error);
        }
    });
});
