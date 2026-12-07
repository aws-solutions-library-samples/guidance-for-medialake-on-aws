/**
 * Exception hierarchy for Media Lake Node.js Lambda functions.
 *
 * Mirrors the Python shared_utilities.exceptions module — same error codes,
 * same HTTP status codes, same structure.
 *
 * Usage:
 *   import { NotFoundError, ValidationError } from '@medialake/utilities';
 *
 *   if (!item) throw new NotFoundError(`Asset ${assetId} not found`);
 */

export class MediaLakeError extends Error {
    readonly errorCode: string;
    readonly statusCode: number;
    readonly field?: string;

    constructor(
        message: string,
        errorCode = 'INTERNAL_ERROR',
        statusCode = 500,
        field?: string,
    ) {
        super(message);
        this.name = 'MediaLakeError';
        this.errorCode = errorCode;
        this.statusCode = statusCode;
        this.field = field;
    }
}

export class ValidationError extends MediaLakeError {
    constructor(message: string, field?: string) {
        super(message, 'VALIDATION_ERROR', 400, field);
        this.name = 'ValidationError';
    }
}

export class NotFoundError extends MediaLakeError {
    constructor(message: string) {
        super(message, 'NOT_FOUND', 404);
        this.name = 'NotFoundError';
    }
}

export class ForbiddenError extends MediaLakeError {
    constructor(message = 'Access denied') {
        super(message, 'FORBIDDEN', 403);
        this.name = 'ForbiddenError';
    }
}

export class TenantMismatchError extends MediaLakeError {
    constructor(message = 'Cross-tenant access denied') {
        super(message, 'TENANT_MISMATCH', 403);
        this.name = 'TenantMismatchError';
    }
}

export class ConflictError extends MediaLakeError {
    constructor(message: string) {
        super(message, 'CONFLICT', 409);
        this.name = 'ConflictError';
    }
}

export class RateLimitedError extends MediaLakeError {
    readonly retryAfter: number;
    readonly limit: number;
    readonly remaining = 0;
    readonly resetTime: number;

    constructor(
        message = 'Rate limit exceeded',
        retryAfter = 60,
        limit = 100,
        resetTime = 0,
    ) {
        super(message, 'RATE_LIMITED', 429);
        this.name = 'RateLimitedError';
        this.retryAfter = retryAfter;
        this.limit = limit;
        this.resetTime = resetTime;
    }
}

export class SystemResourceError extends MediaLakeError {
    constructor(message = 'Cannot modify system resource') {
        super(message, 'SYSTEM_RESOURCE', 403);
        this.name = 'SystemResourceError';
    }
}

export class CircuitBreakerOpenError extends MediaLakeError {
    readonly serviceName: string;

    constructor(serviceName: string) {
        super(
            `Service temporarily unavailable: ${serviceName}`,
            'SERVICE_UNAVAILABLE',
            503,
        );
        this.name = 'CircuitBreakerOpenError';
        this.serviceName = serviceName;
    }
}
