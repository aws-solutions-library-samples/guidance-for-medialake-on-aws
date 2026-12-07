/**
 * @medialake/utilities — Shared utilities for Media Lake Node.js Lambda functions.
 *
 * TypeScript equivalent of the Python shared_utilities layer.
 * Same middleware behavior, same RequestContext structure, same response format.
 *
 * Usage:
 *   import { jsonResponse, getCurrentContext, newId } from '@medialake/utilities';
 *   import { apiMiddleware } from '@medialake/utilities';
 *   import { NotFoundError } from '@medialake/utilities';
 */

// Exceptions
export {
    MediaLakeError,
    ValidationError,
    NotFoundError,
    ForbiddenError,
    TenantMismatchError,
    ConflictError,
    RateLimitedError,
    SystemResourceError,
    CircuitBreakerOpenError,
} from './exceptions.js';

// Request context
export {
    getCurrentContext,
    setRequestContext,
    clearRequestContext,
    runWithContext,
} from './request-context.js';
export type { RequestContext } from './request-context.js';

// Middleware
export { apiMiddleware, backgroundMiddleware, flushMetrics } from './middleware.js';
export type {
    ApiMiddlewareOptions,
    PowertoolsLogger,
    PowertoolsTracer,
    PowertoolsMetrics,
} from './middleware.js';

// Responses
export {
    jsonResponse,
    paginatedResponse,
    errorResponse,
    noContentResponse,
} from './responses.js';
export type {
    ResponseMeta,
    PaginationInfo,
    PaginatedResponseOptions,
} from './responses.js';

// Pagination
export {
    encodeCursor,
    decodeCursor,
    validatePaginationParams,
    calculateOffset,
} from './pagination.js';

// Events
export { publishEvent } from './events.js';
export type { DomainEvent } from './events.js';

// Auth utilities
export {
    requireTenantMatch,
    requireSelfAccess,
    hasPermission,
    hasAnyPermission,
    hasAllPermissions,
    getTokenFromHeader,
} from './auth-utils.js';

// ID utilities
export {
    newId,
    newShortId,
    newPrefixedId,
    newSortableId,
    validateUuid,
    isValidUuid,
} from './id-utils.js';

// Time utilities
export {
    utcIso,
    toIso,
    fromIso,
    ttlFromNow,
    reverseTimestamp,
    epochMs,
    durationMs,
    isExpired,
} from './time-utils.js';
// Canonical health vocabulary — the Node binding of contracts/health/health-bands.json.
// Conformance-tested against the contract in tests/health.test.ts; that test is what
// prevents a service reintroducing its own health strings.
export {
    HEALTH_BANDS,
    LIFECYCLES,
    BAND_RANK,
    BAND_SEVERITY,
    BAND_ALIASES,
    LIFECYCLE_ALIASES,
    LIFECYCLE_HEALTH_APPLIES,
    LIFECYCLE_INCLUDE_IN_ROLLUP,
    resolveBand,
    resolveLifecycle,
    worstBand,
    rollupBands,
    rollupSubjects,
    healthApplies,
    type HealthBand,
    type Lifecycle,
    type HealthSubject,
} from './health.js';
